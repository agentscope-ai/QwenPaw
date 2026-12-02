# -*- coding: utf-8 -*-
"""Browser regressions for chat-history scrolling."""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Page, expect

from config.settings import config
from mocks import (
    agents,
    auth,
    backups,
    channels,
    cron_jobs,
    environments,
    heartbeat,
    models,
    security,
    sessions,
)
from pages.chat_page import ChatPage

CHAT_ID = "88888888-8888-4888-8888-888888888888"


def _register_api_mocks(page: Page) -> None:
    parsed_base = urlsplit(config.server.base_url)
    origin = f"{parsed_base.scheme}://{parsed_base.netloc}"
    api_pattern = re.compile(rf"^{re.escape(origin)}/api/")
    page.route(api_pattern, lambda route: route.fulfill(json={}))
    for mock in (
        auth,
        agents,
        channels,
        sessions,
        cron_jobs,
        heartbeat,
        models,
        security,
        environments,
        backups,
    ):
        mock.register(page)


def _chat_history() -> dict:
    messages = [
        {
            "id": f"history-{index}",
            "role": "user",
            "content": f"history message {index}",
            "metadata": {"original_id": f"history-{index}"},
        }
        for index in range(62, 0, -1)
    ]
    return {"messages": messages, "status": "idle"}


def _register_chat_routes(
    page: Page,
    *,
    status: str | None = None,
    with_older_history: bool = False,
) -> None:
    chat = {
        "id": CHAT_ID,
        "session_id": CHAT_ID,
        "user_id": "admin",
        "channel": "console",
        "name": "Scroll smoke history",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "status": status or "idle",
    }
    groups = [
        {
            "id": "default",
            "name": "Uncategorized",
            "order": 0,
            "kind": "default",
            "source": None,
            "pinned": False,
        },
    ]

    def handle(route) -> None:
        request = route.request
        path = urlsplit(request.url).path
        if request.method != "GET":
            route.fallback()
        elif path == "/api/chats/resolve":
            route.fulfill(json={"agent_id": "default", "chat": chat})
        elif path == "/api/chats/groups":
            route.fulfill(json=groups)
        elif path == "/api/chats":
            route.fulfill(json=[chat])
        elif path == f"/api/chats/{CHAT_ID}/status":
            route.fulfill(json={"status": status or "idle"})
        elif path == f"/api/chats/{CHAT_ID}/thinking":
            route.fulfill(
                json={
                    "model": None,
                    "control": {
                        "kind": "unsupported",
                        "efforts": [],
                        "supports_off": False,
                    },
                    "value": {"level": "inherit"},
                    "effective": {"level": "inherit"},
                    "source": "agent",
                    "reason": None,
                }
            )
        elif path == f"/api/chats/{CHAT_ID}/project-dirs":
            route.fulfill(
                json={
                    "project_dirs": [
                        {
                            "path": "/workspace/default",
                            "label": "Workspace",
                            "exists": True,
                            "nested_with": None,
                            "is_workspace": True,
                        }
                    ],
                    "source": "agent",
                    "agent_project_dir": "/workspace/default",
                }
            )
        elif path == f"/api/chats/{CHAT_ID}/user-messages":
            route.fulfill(json={
                "items": [
                    {
                        "message_id": f"history-{index}",
                        "preview": f"history message {index}",
                        "created_at": "2026-01-01T00:00:00Z",
                        "anchor": f"anchor-{index}",
                    }
                    for index in range(62, 0, -1)
                ],
                "total": 62,
                "has_more": False,
                "next_before": None,
            })
        elif path == f"/api/chats/{CHAT_ID}/messages":
            query = parse_qs(urlsplit(request.url).query)
            messages = _chat_history()["messages"]
            older = bool(query.get("before"))
            limit = int(query.get("limit", [5])[0])
            route.fulfill(json={
                "messages": messages[:limit] if older else messages[-5:],
                "has_more": False,
                "next_before": None,
            })
        elif path == f"/api/chats/{CHAT_ID}":
            history = _chat_history()
            if status is None:
                history["messages"] = history["messages"][-5:]
                history["history"] = {
                    "has_more": True, "next_before": "latest-before",
                }
            else:
                history["status"] = status
                history["messages"] = history["messages"][-24:]
                if with_older_history:
                    history["history"] = {
                        "has_more": True, "next_before": "latest-before",
                    }
            route.fulfill(json=history)
        else:
            route.fallback()

    page.route("**/api/chats**", handle)


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.test_id("CHAT-SCROLL-001")
def test_old_history_bottom_keeps_return_to_latest_visible(
    page: Page,
) -> None:
    """Jump to the oldest message, scroll to the page end, and return."""
    page.set_viewport_size({"width": 1280, "height": 480})
    _register_api_mocks(page)
    _register_chat_routes(page)
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'scroll-smoke-token');"
    )
    chat = ChatPage(page)
    chat.goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    page.locator(ChatPage.CHAT_INPUT).first.wait_for(state="visible")

    directory_button = page.get_by_role(
        "button", name="User message directory"
    )
    directory_button.click()
    directory = page.locator('[class*="navigationDirectoryList"]')
    expect(directory).to_be_visible()
    directory.evaluate(
        "element => { element.scrollTop = 0; "
        "element.dispatchEvent(new Event('scroll')); }"
    )
    oldest_message = directory.locator(
        'button[class*="navigationItem"]'
    ).first
    expect(oldest_message).to_contain_text("history message 62")
    oldest_message.click()

    old_bubble = page.locator("#history-62")
    expect(old_bubble).to_be_in_viewport()
    scroller = page.locator('[data-history-message-window="true"]')
    expect(scroller).to_be_visible()
    assert scroller.evaluate(
        "element => element.scrollHeight > element.clientHeight"
    )
    scroller.evaluate(
        "element => { element.scrollTop = element.scrollHeight; "
        "element.dispatchEvent(new Event('scroll')); }"
    )

    return_to_latest = page.locator(
        '[aria-label="Scroll to bottom"]'
    )
    expect(return_to_latest).to_be_visible()
    return_to_latest.click()
    expect(page.locator("#history-1")).to_be_in_viewport()


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.test_id("CHAT-SCROLL-002")
@pytest.mark.parametrize("status", ["idle", "running"])
def test_message_list_scrolls_with_the_keyboard(
    page: Page,
    status: str,
) -> None:
    """Click or tab into saved history and the live SDK list."""
    page.set_viewport_size({"width": 1366, "height": 705})
    _register_api_mocks(page)
    _register_chat_routes(page, status=status)
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'scroll-smoke-token');"
    )
    chat = ChatPage(page)
    chat.goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    composer = page.locator(ChatPage.CHAT_INPUT).first
    scroller = page.locator(
        '[data-history-message-window="true"]' if status == "idle"
        else '[class*="chat-anywhere-message-list-bubble-scroll"]',
    )
    message = scroller.get_by_text("history message 1", exact=True)
    expect(message).to_be_in_viewport()

    composer.click()
    message.click()
    expect(scroller).to_be_focused()

    page.keyboard.press("Shift+Tab")
    expect(scroller).not_to_be_focused()
    page.keyboard.press("Tab")
    expect(scroller).to_be_focused()
    expect(scroller).to_have_css("outline-style", "solid")

    element = scroller.element_handle()
    top = scroller.evaluate("el => el.scrollTop")
    page.keyboard.press("PageUp")
    page.wait_for_function(
        "([el, top]) => el.scrollTop < top - 1", arg=[element, top],
    )

    message.scroll_into_view_if_needed()
    message.dblclick()
    assert page.evaluate("window.getSelection().toString().trim()")

    composer.click()
    copy = scroller.locator("#history-1").get_by_role("button", name="Copy")
    message.hover()
    copy.click()
    expect(scroller).not_to_be_focused()

    scroller.hover()
    top = scroller.evaluate("el => el.scrollTop")
    page.mouse.wheel(0, -300)
    page.wait_for_function(
        "([el, top]) => el.scrollTop < top - 1", arg=[element, top],
    )

    composer.click()
    page.keyboard.press("ArrowUp")
    expect(composer).to_be_focused()


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.test_id("CHAT-SCROLL-003")
def test_arrow_up_leaves_live_list_bottom_during_updates(page: Page) -> None:
    """Streaming content must not cancel native keyboard scrolling."""
    page.set_viewport_size({"width": 1366, "height": 705})
    _register_api_mocks(page)
    _register_chat_routes(page, status="running")
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'scroll-smoke-token');"
    )
    ChatPage(page).goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    scroller = page.locator(
        '[class*="chat-anywhere-message-list-bubble-scroll"]',
    )
    scroller.get_by_text("history message 1", exact=True).click()
    expect(scroller).to_be_focused()
    assert scroller.evaluate("el => el.scrollTop") == 0

    # Simulate streamed content updates starting with the keyboard gesture.
    scroller.evaluate(
        """el => {
            el.addEventListener("keydown", () => {
                const bubble = el.querySelector(
                    "#history-1 .qwenpaw-bubble-content"
                );
                const text = bubble.appendChild(document.createTextNode(""));
                const until = performance.now() + 350;
                function appendChunk(now) {
                    text.appendData(" chunk");
                    if (now < until) requestAnimationFrame(appendChunk);
                    else el.dataset.testStreamDone = "true";
                }
                requestAnimationFrame(appendChunk);
            }, { once: true });
        }""",
    )
    page.keyboard.press("ArrowUp")
    expect(scroller).to_have_attribute("data-test-stream-done", "true")
    assert scroller.evaluate("el => el.scrollTop") < -24

    scroller.hover()
    page.mouse.wheel(0, 300)
    page.wait_for_function(
        "el => Math.abs(el.scrollTop) < 1", arg=scroller.element_handle(),
    )
    scroller.evaluate(
        """el => {
            const event = new KeyboardEvent("keydown", {
                key: "ArrowUp", metaKey: true, cancelable: true
            });
            el.dispatchEvent(event);
            el.dataset.testCommandUpPrevented = String(
                event.defaultPrevented
            );
        }""",
    )
    expect(scroller).to_have_attribute(
        "data-test-command-up-prevented", "false",
    )


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.test_id("CHAT-SCROLL-004")
def test_loading_older_history_keeps_keyboard_focus(page: Page) -> None:
    """Home transfers focus to history so PageUp can continue reading."""
    page.set_viewport_size({"width": 1366, "height": 705})
    _register_api_mocks(page)
    _register_chat_routes(page, status="running", with_older_history=True)
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'scroll-smoke-token');"
    )
    ChatPage(page).goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    live = page.locator(
        '[class*="chat-anywhere-message-list-bubble-scroll"]',
    )
    live.get_by_text("history message 1", exact=True).click()
    expect(live).to_be_focused()

    page.keyboard.press("Home")
    history = page.locator('[data-history-message-window="true"]')
    expect(history).to_be_visible()
    expect(history).to_be_focused()
    assert history.evaluate("el => el.scrollHeight > el.clientHeight")

    element = history.element_handle()
    top = history.evaluate("el => el.scrollTop")
    page.keyboard.press("PageUp")
    page.wait_for_function(
        "([el, top]) => el.scrollTop < top - 1", arg=[element, top],
    )


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.test_id("CHAT-SCROLL-005")
def test_history_load_does_not_steal_composer_focus(page: Page) -> None:
    """Typing in the composer remains uninterrupted during history loading."""
    page.set_viewport_size({"width": 1366, "height": 705})
    _register_api_mocks(page)
    _register_chat_routes(page, status="running", with_older_history=True)
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'scroll-smoke-token');"
    )
    page.add_init_script(
        """
        (() => {
          const originalFetch = window.fetch.bind(window);
          window.releaseOlderHistory = null;
          window.fetch = (input, init) => {
            const url = typeof input === "string" ? input : input.url;
            if (url.includes("/messages?") && url.includes("before=")) {
              return new Promise((resolve, reject) => {
                window.releaseOlderHistory = () => {
                  window.releaseOlderHistory = null;
                  originalFetch(input, init).then(resolve, reject);
                };
              });
            }
            return originalFetch(input, init);
          };
        })();
        """
    )
    ChatPage(page).goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    live = page.locator(
        '[class*="chat-anywhere-message-list-bubble-scroll"]',
    )
    live.get_by_text("history message 1", exact=True).click()
    page.keyboard.press("Home")
    page.wait_for_function(
        "window.releaseOlderHistory !== null",
    )

    composer = page.locator(ChatPage.CHAT_INPUT).first
    composer.fill("still typing")
    page.evaluate("window.releaseOlderHistory()")
    expect(
        page.locator('[data-history-message-window="true"]')
    ).to_be_visible()
    expect(composer).to_be_focused()
    expect(composer).to_have_value("still typing")


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.test_id("CHAT-SCROLL-006")
def test_end_from_copy_button_restores_live_follow(page: Page) -> None:
    """End on copy reaches live bottom and resumes streaming follow."""
    page.set_viewport_size({"width": 1366, "height": 705})
    _register_api_mocks(page)
    _register_chat_routes(page, status="running")
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'scroll-smoke-token');"
        "localStorage.setItem('language', 'en');"
    )
    ChatPage(page).goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    scroller = page.locator(
        '[class*="chat-anywhere-message-list-bubble-scroll"]',
    )
    scroller.get_by_text("history message 1", exact=True).wait_for()
    scroller.hover()
    element = scroller.element_handle()
    page.mouse.wheel(0, -300)
    page.wait_for_function("el => el.scrollTop < -24", arg=element)

    copy = scroller.locator("#history-24").get_by_role("button", name="Copy")
    copy.hover()
    copy.click()
    expect(copy).to_be_focused()
    page.wait_for_timeout(300)
    expect(scroller).not_to_have_js_property("scrollTop", 0)

    return_to_latest = page.get_by_role("button", name="Scroll to bottom")
    expect(return_to_latest).to_be_visible()
    page.keyboard.press("End")
    expect(scroller).to_have_js_property("scrollTop", 0)
    expect(return_to_latest).to_be_hidden()

    latest_content = scroller.locator("#history-1 .qwenpaw-bubble-content")
    height = scroller.evaluate("el => el.scrollHeight")
    latest_content.evaluate(
        """el => {
            for (let i = 0; i < 30; i++) {
                const paragraph = document.createElement("p");
                paragraph.textContent = "Additional streamed reply content.";
                el.append(paragraph);
            }
        }""",
    )
    page.wait_for_function(
        "([el, height]) => el.scrollHeight > height + 100",
        arg=[element, height],
    )
    expect(scroller).to_have_js_property("scrollTop", 0)
    expect(return_to_latest).to_be_hidden()


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.test_id("CHAT-SCROLL-007")
def test_end_in_nested_tool_output_keeps_chat_position(page: Page) -> None:
    """End scrolls long tool output without moving the chat list."""
    page.set_viewport_size({"width": 1366, "height": 705})
    _register_api_mocks(page)
    _register_chat_routes(page, status="running")
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'scroll-smoke-token');"
        "localStorage.setItem('language', 'en');"
    )
    ChatPage(page).goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    scroller = page.locator(
        '[class*="chat-anywhere-message-list-bubble-scroll"]',
    )
    scroller.get_by_text("history message 1", exact=True).wait_for()
    message = scroller.locator("#history-24 .qwenpaw-bubble-content")
    message.evaluate(
        """content => {
            const card = document.createElement("section");
            card.dataset.testid = "read-file-tool-card";
            const copy = document.createElement("button");
            copy.type = "button";
            copy.setAttribute("aria-label", "Copy");
            copy.textContent = "Copy";
            const output = document.createElement("pre");
            output.id = "nested-tool-output";
            Object.assign(output.style, {
                display: "block",
                maxHeight: "120px",
                overflowY: "auto",
                whiteSpace: "pre",
                width: "300px",
                margin: "0",
            });
            output.textContent = Array.from(
                { length: 120 }, (_, index) => `line ${index + 1}`,
            ).join("\\n");
            card.append(copy, output);
            content.append(card);
        }""",
    )
    tool_card = scroller.locator('[data-testid="read-file-tool-card"]')
    copy = tool_card.get_by_role("button", name="Copy")
    output = tool_card.locator("#nested-tool-output")
    scroller.hover()
    element = scroller.element_handle()
    page.mouse.wheel(0, -300)
    page.wait_for_function("el => el.scrollTop < -24", arg=element)

    copy.evaluate("button => button.focus()")
    expect(copy).to_be_focused()
    page.keyboard.press("Tab")
    expect(output).to_be_focused()
    outer_top = scroller.evaluate("el => el.scrollTop")
    output_handle = output.element_handle()

    return_to_latest = page.get_by_role("button", name="Scroll to bottom")
    expect(return_to_latest).to_be_visible()
    page.keyboard.press("End")
    page.wait_for_function(
        "el => el.scrollTop === el.scrollHeight - el.clientHeight",
        arg=output_handle,
    )
    expect(scroller).to_have_js_property("scrollTop", outer_top)
    expect(return_to_latest).to_be_visible()
