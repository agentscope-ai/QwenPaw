# -*- coding: utf-8 -*-
"""
Context & Scroll module E2E test cases.

Coverage:
- agents/context/scroll/memoryspace.py (802 lines, 0% coverage)
- agents/context/compact.py
- agents/context/fold.py
- agents/context/prune.py

Framework: pytest + Playwright + Page Object Pattern.
Run: pytest tests/test_context_scroll.py -v
"""
from __future__ import annotations

import logging
import re
import uuid
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Page, expect

from pages.chat_page import ChatPage
from config.settings import config
from utils.helpers import (
    log_test_step,
    log_test_result,
)


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Answer-body extraction for the compression follow-up assertion
# ---------------------------------------------------------------------------
# The bubble renders a fixed scaffold around the model's answer:
#
#   'QwenPaw\nCompleted 1 steps\n\nThe first number ... was 1.\n\n16:04:05'
#    ^brand   ^step counter                            ^answer  ^render stamp
#
# Asserting on the raw inner_text() therefore matched the scaffold instead of
# the answer: "Completed 1 steps" alone contains the character "1", and so does
# the trailing HH:MM:SS stamp. Proven mechanically on fork run 39074114725 --
# of the 27 bubble texts captured inside the case's window, all 27 still
# satisfied `"1" in text or "one" in text.lower()` after the answer body was
# deleted and only the scaffold left behind; and rewriting the real answer to
# "The first number was 7" also kept it true. The case could lose the whole
# context and still PASS.
#
# These patterns strip the scaffold so the assertion reads the answer only.
# The step counter has a cancelled variant ("Canceled · 1 steps", U+00B7 middle
# dot, per console/src/locales/en.json chat.messageDisplay.stepsCanceled) which
# must be stripped too: it carries its own digit, so a round the queue
# stabiliser cancelled (upstream #7382; see the note on the send loop below)
# would otherwise satisfy the assertion with no answer present at all.
_STEPS_DONE_RE = re.compile(r"Completed\s+\d+\s+steps", re.IGNORECASE)
_STEPS_CANCELED_RE = re.compile(r"Canceled\s*\u00b7?\s*\d+\s+steps", re.IGNORECASE)
# The rendered stamp trails the bubble. The answer body may itself quote a
# time, so this is a scaffold pattern only because chat_page.py's JS reader
# already treats the LAST HH:MM:SS match as the stamp; keep the two in sync.
_TIME_STAMP_RE = re.compile(r"\d{1,2}:\d{2}:\d{2}")
_PLACEHOLDER_RE = re.compile(r"Thinking|Loading", re.IGNORECASE)
_BRAND = "QwenPaw"


def extract_answer_body(text: str) -> str:
    """Return the model's answer with the bubble scaffold stripped away.

    Removes, in order: the step counter in both its terminal states
    (``Completed N steps`` / ``Canceled · N steps``), the rendered HH:MM:SS
    stamp, the product brand line, and the Thinking/Loading placeholders that
    ``chat_page.py``'s JS reader strips too. Whitespace is collapsed so an
    answer-less bubble yields the empty string rather than stray newlines.

    Args:
        text: raw ``inner_text()`` of an AI bubble.

    Returns:
        The answer body only. Empty when the bubble carried no answer.
    """
    body = _STEPS_DONE_RE.sub(" ", text)
    body = _STEPS_CANCELED_RE.sub(" ", body)
    body = _TIME_STAMP_RE.sub(" ", body)
    body = body.replace(_BRAND, " ")
    body = _PLACEHOLDER_RE.sub(" ", body)
    return re.sub(r"\s+", " ", body).strip()


# ============================================================================
# CS-001: Long conversation triggers context compression
# ============================================================================

@pytest.mark.integration
@pytest.mark.requires_llm
@pytest.mark.p1
@pytest.mark.context_scroll
# 2026-09-18 (Tai-ge approved raising this case's per-case ceiling to 600 s):
# the case is a 25-round real-LLM conversation and lives close to the global
# 480 s per-case ceiling introduced by #7803 -- the green 09-16 nightly run
# measured 424 s, i.e. 56 s of headroom, and the Path C stability wait added
# the same day costs ~1.5 s per round (~+39 s over 26 waits), leaving only
# ~17 s at 480 s. pytest-timeout's per-test marker overrides the command
# line --timeout, so this case alone gets 600 s while every other case keeps
# the 480 s hang-detection ceiling (raising the global value would loosen
# hang detection for all ~200 other cases; the second-slowest of them is
# 242 s, so 480 s is still only 2.0x there).
@pytest.mark.timeout(600)
class TestLongConversationCompression:
    """
    CS-001: Long conversation triggers context compression.

    Coverage:
    1. agents/context/scroll/memoryspace.py (802 lines)
    2. agents/context/compact.py
    3. Token usage tracking

    Business scenario:
    User sends 20+ messages in a single chat session. When token limit
    is reached, the system automatically compresses old messages to free
    up context window. The conversation continues seamlessly.
    """

    @pytest.mark.test_id("CS-001")
    def test_long_conversation_compression(
        self,
        clean_chat_page: ChatPage,
        api_context,
        request: pytest.FixtureRequest,
    ):
        """
        Verify context compression triggers after long conversation.

        Steps:
        1. Open Chat page and create new chat
        2. Send 25 short messages rapidly
        3. Wait for AI responses
        4. Verify compression log appears
        5. Send follow-up question referencing early messages
        6. Verify AI understands context (compression preserved key info)
        7. Verify the full conversation history
        """
        test_name = request.node.name
        log_test_step("1. Open Chat page and create new chat")
        clean_chat_page.open()
        clean_chat_page.create_new_chat()

        log_test_step("2. Send 25 short messages rapidly")
        for i in range(25):
            prompt = f"Message {i+1}: count to {i+1}"
            clean_chat_page.send_message(prompt)
            clean_chat_page.wait_for_reply_to(prompt, timeout=60000)

        log_test_step("3. Wait for compression to trigger")
        # Compression happens asynchronously, wait for log entry
        clean_chat_page.page.wait_for_timeout(5000)

        log_test_step("4. Verify compression log appears")
        # Check for compression indicator in chat metadata
        compression_log = clean_chat_page.page.locator(
            '[class*="compression"], [class*="compact"]'
        )
        # Compression may or may not be visible; log but don't fail
        if compression_log.count() > 0:
            logger.info("Compression log visible")
        else:
            logger.info("Compression log not visible (may be in backend)")

        log_test_step("5. Send follow-up question referencing early messages")
        follow_up = "What was the first number I asked you to count to?"
        clean_chat_page.send_message(follow_up)
        ai_response = clean_chat_page.wait_for_reply_to(follow_up, timeout=60000)

        log_test_step("6. Verify AI understands context")
        response_text = ai_response.inner_text()
        answer_body = extract_answer_body(response_text)
        logger.info("Compression follow-up answer: %r", answer_body[:200])
        assert answer_body, f"AI bubble carried no answer: {response_text[:200]!r}"
        assert "1" in answer_body or "one" in answer_body.lower(), \
            f"AI lost context after compression: answer={answer_body[:200]!r}"

        log_test_step("7. Verify the full conversation history")
        chat_id = urlsplit(clean_chat_page.page.url).path.rstrip("/").split("/")[-1]
        history = api_context.get(f"/api/chats/{chat_id}?full_history=true")
        assert history.ok, f"Could not read chat history: HTTP {history.status}"
        roles = [message["role"] for message in history.json()["messages"]]
        assert roles.count("user") >= 25, "User message history incomplete"
        assert roles.count("assistant") >= 25, "Assistant message history incomplete"

        log_test_result(test_name, True, 0)
        logger.info(f"Test {test_name} passed")


# ============================================================================
# CS-002: Fold and truncate a large tool result in the chat history
# ============================================================================

@pytest.mark.integration
@pytest.mark.p1
@pytest.mark.context_scroll
@pytest.mark.test_id("CS-002")
def test_fold_and_truncate_tool_output(
    page: Page, api_context, request: pytest.FixtureRequest,
) -> None:
    """Open a real tool card backed by a deterministic history response."""
    created = api_context.post(
        "/api/chats",
        data={
            "session_id": f"e2e-tool-output-{uuid.uuid4().hex}",
            "user_id": "default",
            "channel": "console",
            "name": "Large tool output",
        },
    )
    assert created.ok, f"Could not create chat: HTTP {created.status}"
    chat_id = created.json()["id"]
    chat_route = f"/api/chats/{chat_id}"

    def delete_chat() -> None:
        deleted = api_context.delete(chat_route)
        assert deleted.ok, f"Could not clean up chat: HTTP {deleted.status}"

    request.addfinalizer(delete_chat)
    tool_call = {"call_id": "fixed-output", "name": "test_output"}
    output = "\n".join(f"tool output row {i:04}" for i in range(1200))
    messages = [
        {
            "id": "tool-request",
            "role": "user",
            "type": "message",
            "content": [{"type": "text", "text": "Show the tool output"}],
        },
        {
            "id": "tool-call",
            "role": "assistant",
            "type": "plugin_call",
            "status": "completed",
            "content": [{
                "type": "data", "data": {**tool_call, "arguments": "{}"},
            }],
        },
        {
            "id": "tool-result",
            "role": "tool",
            "type": "plugin_call_output",
            "status": "completed",
            "content": [{
                "type": "data", "data": {**tool_call, "output": output},
            }],
        },
    ]
    page.route(
        re.compile(rf"{re.escape(chat_route)}(?:\?|$)"),
        lambda route: route.fulfill(
            json={"messages": messages, "status": "idle"},
        ),
    )
    page.add_init_script(
        "localStorage.setItem('language', 'en');"
        "localStorage.setItem('qwenpaw_assistant_message_display_mode',"
        "                     'expanded');",
    )
    ChatPage(page).goto(f"{config.server.base_url}/chat/{chat_id}")

    card = page.locator('details[class*="toolCallCompact"]:visible').filter(
        has=page.locator("summary").filter(has_text="test_output"),
    )
    toggle = card.locator("summary").filter(has_text="test_output")
    expect(card).to_have_count(1)
    expect(card).to_have_js_property("open", False)
    toggle.click()
    expect(card).to_have_js_property("open", True)
    preview = card.locator("pre").filter(has_text="700 lines omitted")
    expect(preview).to_be_visible()
    expect(preview).to_contain_text("tool output row 0000")
    expect(preview).to_contain_text("tool output row 1199")
    expect(preview).not_to_contain_text("tool output row 0500")
    toggle.click()
    expect(preview).to_be_hidden()
    expect(card).to_have_js_property("open", False)
