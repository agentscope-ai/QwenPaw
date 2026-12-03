# -*- coding: utf-8 -*-
"""Browser regression for returning from an old chat-history page."""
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


def _register_chat_routes(page: Page) -> None:
    chat = {
        "id": CHAT_ID,
        "session_id": CHAT_ID,
        "user_id": "admin",
        "channel": "console",
        "name": "Scroll smoke history",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "status": "idle",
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
            route.fulfill(json={"status": "idle"})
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
            route.fulfill(json={
                "messages": messages[:int(query.get("limit", [5])[0])]
                    if older else messages[-5:],
                "has_more": False,
                "next_before": None,
            })
        elif path == f"/api/chats/{CHAT_ID}":
            history = _chat_history()
            history["messages"] = history["messages"][-5:]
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


SWITCH_B = "88888888-8888-4888-8888-888888888889"
SWITCH_C = "88888888-8888-4888-8888-888888888890"


def _switch_fixture(page: Page, running=False, failures=0):
    _register_api_mocks(page)
    _register_chat_routes(page)
    held = []
    submissions = []
    chats = [
        {
            "id": chat_id,
            "session_id": chat_id,
            "user_id": "admin",
            "channel": "console",
            "name": name,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "status": "running" if running and chat_id == SWITCH_B else "idle",
        }
        for chat_id, name in (
            (CHAT_ID, "Switch source A"),
            (SWITCH_B, "Switch target B"),
            (SWITCH_C, "Switch target C"),
        )
    ]

    def history(chat_id):
        return {
            "messages": [
                {
                    "id": f"message-{chat_id}",
                    "role": "user",
                    "content": f"History for {chat_id}",
                }
            ],
            "status": next(c["status"] for c in chats if c["id"] == chat_id),
        }

    def handle(route):
        nonlocal failures
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if route.request.method == "POST":
            body = route.request.post_data_json
            if not body.get("reconnect"):
                submissions.append(body)
            route.fulfill(content_type="text/event-stream", body="")
        elif path == "/api/chats":
            route.fulfill(json=chats)
        elif path == "/api/chats/resolve":
            ref = parse_qs(parsed.query)["chat_id"][0]
            chat = next(c for c in chats if c["id"] == ref)
            route.fulfill(json={"agent_id": "default", "chat": chat})
        elif path == f"/api/chats/{SWITCH_B}":
            if failures:
                if failures == 1:
                    failures = 0
                route.fulfill(status=500, json={"detail": "Mock failure"})
            else:
                held.append(route)
                page.evaluate(
                    "window.__heldSwitchCount = "
                    "(window.__heldSwitchCount || 0) + 1"
                )
        elif (
            path.endswith("/thinking") or path == "/api/chats/thinking-default"
        ):
            route.fulfill(
                json={
                    "model": "gpt-4",
                    "provider_id": "openai",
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
        elif path.endswith("/project-dirs"):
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
        elif path.endswith("/steer"):
            route.fulfill(
                json={
                    "scope": "default",
                    "turn_id": None,
                    "can_steer": False,
                    "needs_sync": False,
                    "receipts": [],
                }
            )
        elif path.endswith("/user-messages"):
            route.fulfill(json={"items": [], "total": 1, "has_more": False})
        elif path.endswith("/messages"):
            route.fulfill(json={"messages": [], "has_more": False})
        elif path in (f"/api/chats/{CHAT_ID}", f"/api/chats/{SWITCH_C}"):
            route.fulfill(json=history(path.rsplit("/", 1)[-1]))
        elif path.endswith("/status"):
            route.fulfill(json={"status": "idle"})
        else:
            route.fallback()

    page.route("**/api/chats**", handle)
    page.route("**/api/console/chat**", handle)
    page.route(
        "**/api/workspace/project-directory/dirs",
        lambda route: route.fulfill(
            json={"project_dirs": [], "workspace_dir": "/workspace/default"},
        ),
    )
    return held, submissions, history


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("compact", [False, True])
def test_session_switch_pending_feedback_and_cancel(page, running, compact):
    page.set_viewport_size({"width": 390 if compact else 1280, "height": 844})
    held, submissions, history = _switch_fixture(page, running)
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'switch-smoke-token');"
        "localStorage.setItem('qwenpaw_sidebar_collapsed', "
        f"'{str(compact).lower()}');"
    )
    page.goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    composer = page.locator(ChatPage.CHAT_INPUT).first
    expect(composer).to_be_editable()
    composer.fill("Keep draft A")
    if compact:
        page.get_by_role("button", name="Chat history", exact=True).click()
    page.get_by_role("button", name="Switch target B", exact=True).click()
    page.wait_for_function("location.pathname.includes('88888888')")
    expect(
        page.get_by_role("status").filter(has_text="Switch target B")
    ).to_be_visible()
    assert page.url.endswith(CHAT_ID)
    assert held
    assert composer.evaluate("el => !!el.closest('[inert]')")
    page.keyboard.press("Enter")
    page.locator(ChatPage.SEND_BTN).first.evaluate("el => el.click()")
    assert submissions == []
    if compact:
        page.get_by_role("button", name="Chat history", exact=True).click()
    source = page.locator('[role="button"][aria-label="Switch source A"]')
    expect(source).to_have_attribute("aria-current", "page")
    source.click()
    expect(composer).to_be_editable()
    assert not composer.evaluate("el => !!el.closest('[inert]')")
    expect(composer).to_have_text("Keep draft A")
    for route in held:
        route.fulfill(json=history(SWITCH_B))
    expect(page).to_have_url(re.compile(f"/chat/{CHAT_ID}$"))
    expect(
        page.get_by_role("status").filter(has_text="Switch target B")
    ).to_have_count(0)
    with page.expect_response(
        lambda response: "/api/console/chat" in response.url
        and response.request.method == "POST"
    ):
        composer.press("Enter")
    assert len(submissions) == 1
    assert submissions[0]["session_id"] == CHAT_ID


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.parametrize("failures", [0, 1, 2])
@pytest.mark.parametrize("running", [False, True])
def test_session_switch_success_fallback_and_retry(page, failures, running):
    page.set_viewport_size({"width": 1280, "height": 844})
    held, submissions, history = _switch_fixture(page, running, failures)
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'switch-smoke-token');"
        "localStorage.setItem('qwenpaw_sidebar_collapsed', 'false');"
    )
    page.goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    composer = page.locator(ChatPage.CHAT_INPUT).first
    expect(composer).to_be_editable()
    page.get_by_role("button", name="Switch target B", exact=True).click()
    if failures == 2:
        expect(page.get_by_role("alert")).to_be_visible()
    else:
        page.wait_for_function("window.__heldSwitchCount >= 1")

    def recover(route):
        if failures == 2 and not page.evaluate(
            "Boolean(window.__switchRecover)"
        ):
            route.fulfill(status=500, json={"detail": "Mock failure"})
        else:
            route.fulfill(json=history(SWITCH_B))

    if failures == 2:
        page.evaluate("""() => {
            document.addEventListener('click', event => {
                if (event.target.closest('button')?.textContent === 'Retry')
                    window.__switchRecover = true;
            }, true);
        }""")
    page.route(re.compile(rf"/api/chats/{SWITCH_B}(?:\?|$)"), recover)
    if failures == 2:
        page.get_by_role("button", name="Retry", exact=True).click()
    for route in held:
        route.fulfill(json=history(SWITCH_B))
    expect(page).to_have_url(re.compile(f"/chat/{SWITCH_B}$"))
    expect(
        page.get_by_text(f"History for {SWITCH_B}", exact=True)
    ).to_be_visible()
    page.wait_for_function(
        "!document.querySelector('[class*=ChatSessionTransition] [inert]')"
    )
    expect(composer).to_be_editable()
    expect(page.get_by_role("alert")).to_have_count(0)
    composer.fill("Only send to B")
    with page.expect_request(
        lambda req: "/api/console/chat" in req.url and req.method == "POST"
    ) as sent:
        composer.press("Enter")
    assert sent.value.post_data_json["session_id"] == SWITCH_B
    assert all(item["session_id"] == SWITCH_B for item in submissions)


@pytest.mark.ui_smoke
@pytest.mark.chat
@pytest.mark.parametrize("destination", ["c", "new", "settings"])
def test_session_switch_abandoned_target_cannot_navigate(page, destination):
    page.set_viewport_size({"width": 1280, "height": 844})
    held, _, history = _switch_fixture(page)
    if destination == "settings":
        page.route(
            "**/api/profile/avatars",
            lambda route: route.fulfill(
                json={"selected": None, "history": []},
            ),
        )
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'switch-smoke-token');"
        "localStorage.setItem('qwenpaw_sidebar_collapsed', 'false');"
    )
    page.goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    expect(page.locator(ChatPage.CHAT_INPUT).first).to_be_editable()
    page.get_by_role("button", name="Switch target B", exact=True).click()
    page.wait_for_function("window.__heldSwitchCount >= 1")
    if destination == "c":
        page.get_by_role("button", name="Switch target C", exact=True).click()
        expected = f"/chat/{SWITCH_C}"
    elif destination == "new":
        page.get_by_role("button", name="New task", exact=True).first.click()
        expected = "/chat"
    else:
        page.get_by_role("button", name="Settings", exact=True).click()
        menu = page.get_by_role("dialog", name="Settings")
        menu.get_by_role("button", name="Settings", exact=True).click()
        expect(page.get_by_role("navigation", name="Settings")).to_be_visible()
        expected = "/settings/general"
    expect(page).to_have_url(re.compile(f"{expected}$"))
    for route in held:
        route.fulfill(json=history(SWITCH_B))
    expect(page).to_have_url(re.compile(f"{expected}$"))


@pytest.mark.ui_smoke
@pytest.mark.chat
def test_switch_cancels_send_waiting_for_model_lookup(page: Page):
    page.set_viewport_size({"width": 1280, "height": 844})
    held, submissions, history = _switch_fixture(page)
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'switch-smoke-token');"
        "localStorage.setItem('qwenpaw_sidebar_collapsed', 'false');"
    )
    page.goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    composer = page.locator(ChatPage.CHAT_INPUT).first
    target = page.get_by_role("button", name="Switch target B", exact=True)
    expect(composer).to_be_editable()
    expect(target).to_be_visible()

    model_routes = []

    def hold_model(route):
        model_routes.append(route)
        page.evaluate("window.__switchModelHeld = true")

    page.route(
        re.compile(rf"/api/chats/{CHAT_ID}/thinking(?:\?|$)"), hold_model,
    )
    composer.fill("Not yet sent")
    composer.press("Enter")
    page.wait_for_function("window.__switchModelHeld")
    stop = page.get_by_role("button", name="Stop generating", exact=True)
    expect(stop).to_be_visible()
    target.click()
    page.wait_for_function("window.__heldSwitchCount >= 1")
    source = page.locator('[role="button"][aria-label="Switch source A"]')
    source.click()
    for route in model_routes:
        route.fulfill(json={"provider_id": "openai", "model": "gpt-4"})
    expect(stop).to_have_count(0)
    expect(composer).to_have_text("Not yet sent")
    for route in held:
        route.fulfill(json=history(SWITCH_B))
    assert submissions == []


@pytest.mark.ui_smoke
@pytest.mark.chat
def test_late_first_send_allocation_does_not_cancel_sidebar_switch(page: Page):
    page.set_viewport_size({"width": 1280, "height": 844})
    held, submissions, history = _switch_fixture(page)
    page.add_init_script(
        "localStorage.setItem('qwenpaw_auth_token', 'switch-smoke-token');"
        "localStorage.setItem('qwenpaw_sidebar_collapsed', 'false');"
    )
    allocations = []

    def hold_allocation(route):
        if route.request.method == "POST":
            allocations.append(route)
            page.evaluate("window.__switchAllocationHeld = true")
        else:
            route.fallback()

    page.route(re.compile(r"/api/chats(?:\?|$)"), hold_allocation)
    page.goto(f"{config.server.base_url}/chat")
    composer = page.locator(ChatPage.CHAT_INPUT).first
    expect(composer).to_be_editable()
    composer.fill("First message")
    composer.press("Enter")
    page.wait_for_function("window.__switchAllocationHeld")
    page.get_by_role("button", name="Switch target B", exact=True).click()
    page.wait_for_function("window.__heldSwitchCount >= 1")
    allocation = allocations[0]
    allocation.fulfill(
        json={
            **allocation.request.post_data_json,
            "id": "88888888-8888-4888-8888-888888888891",
            "name": "Allocated draft",
            "status": "idle",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        },
    )
    expect(
        page.get_by_role("button", name="Allocated draft", exact=True),
    ).to_be_visible()
    expect(page).to_have_url(re.compile(r"/chat$"))
    expect(
        page.get_by_role("status").filter(has_text="Switch target B"),
    ).to_be_visible()
    for route in held:
        route.fulfill(json=history(SWITCH_B))
    expect(page).to_have_url(re.compile(rf"/chat/{SWITCH_B}$"))
    expect(composer).to_be_editable()
    assert submissions == []
