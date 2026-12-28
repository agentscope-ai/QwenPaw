# -*- coding: utf-8 -*-
"""ChatNext counterparts of the 24 legacy scroll and switch cases."""

import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from config.settings import config
from test_chat_scroll_smoke import (
    CHAT_ID,
    SWITCH_B,
    SWITCH_C,
    _switch_fixture,
    _chat_history,
)

EDITOR = '[contenteditable="true"][role="textbox"]'
SCROLL = "[data-code-scroll-root]"


def _open(
    page,
    running=False,
    failures=0,
    compact=False,
    new=False,
    older=False,
    native=False,
    steer=False,
    locale="en",
    dark=False,
):
    page.set_viewport_size({"width": 390 if compact else 1366, "height": 705})
    page.add_init_script("""
        localStorage.setItem("qwenpaw_conversation_version", "next");
        localStorage.setItem("qwenpaw_auth_token", "switch-smoke-token");
        localStorage.setItem("qwenpaw_sidebar_collapsed", "false");
        localStorage.setItem("language", "LOCALE");
    """.replace("LOCALE", locale))
    theme = "dark" if dark else "light"
    page.add_init_script(f"localStorage.setItem('qwenpaw-theme', '{theme}');")
    held, submissions, _ = _switch_fixture(page, running)
    page.route(
        "**/api/profile/avatars",
        lambda r: r.fulfill(
            json={"selected": None, "history": []},
        ),
    )
    reads = []
    messages = _chat_history()["messages"]
    if steer:
        messages[-18].update(
            content="Extra instruction",
            metadata={
                "input_kind": "steer",
                "timestamp": "2026-01-01T00:00:00Z",
            },
        )

    def resolve(route):
        nonlocal failures
        query = parse_qs(urlsplit(route.request.url).query)
        if query["chat_id"][0] != SWITCH_B:
            route.fallback()
        elif failures:
            failures -= 1
            route.fulfill(status=500, json={"detail": "Mock failure"})
        else:
            held.append(route)
            page.evaluate("window.targetHeld = true")

    def history(route):
        url = urlsplit(route.request.url)
        if url.path.split("/")[-2] != CHAT_ID:
            route.fulfill(
                json={
                    "messages": [
                        {
                            "id": "target",
                            "role": "user",
                            "content": "Target history",
                        }
                    ],
                    "has_more": False,
                }
            )
            return
        before = parse_qs(url.query).get("before")
        reads.append(before)
        route.fulfill(
            json={
                "messages": (
                    messages[:24]
                    if before == ["anchor-62"]
                    else messages[-48:-24] if before else messages[-24:]
                ),
                "has_more": bool(older and not before),
                "next_before": "prior" if older and not before else None,
                "snapshot": "snapshot",
            }
        )

    page.route("**/api/chats/resolve?*", resolve)
    page.route(
        re.compile(r"/api/chats/[^/]+/user-messages(?:\?|$)"),
        lambda r: r.fulfill(
            json={
                "items": [
                    {
                        "message_id": m["id"],
                        "preview": m["content"],
                        "anchor": "anchor-" + m["id"].split("-")[1],
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                    for m in messages
                    if m["content"] != "Extra instruction"
                ],
                "total": len(messages),
                "has_more": False,
            }
        ),
    )
    page.route(re.compile(r"/api/chats/[^/]+/messages(?:\?|$)"), history)
    page.route("**/api/tool-calls/**", lambda r: r.fulfill(json={"items": []}))
    if native:
        page.route(
            "**/api/agents",
            lambda route: route.fulfill(
                json={
                    "agents": [
                        {
                            "id": "default",
                            "name": "Default Agent",
                            "backend": "qwenpaw",
                            "enabled": True,
                        }
                    ],
                }
            ),
        )
        page.route("**/api/loops", lambda r: r.fulfill(json=[]))
    if running:
        # Keep the active stream open until this visit is disposed.
        def reconnect(route):
            if route.request.post_data_json.get("reconnect"):
                return
            route.fallback()

        page.route("**/api/console/chat**", reconnect)
        page.route(
            re.compile(r"/api/chats/[^/]+/status(?:\?|$)"),
            lambda r: r.fulfill(json={"status": "running"}),
        )
    suffix = "" if new else f"/{CHAT_ID}"
    page.goto(f"{config.server.base_url}/chat{suffix}")
    page.set_default_timeout(8000)
    expect(page.locator(EDITOR).first).to_be_visible(timeout=20000)
    return held, submissions, reads


def _choose(page, name="Switch target B", compact=False):
    if compact:
        page.get_by_role("button", name="Chat history", exact=True).click()
    page.get_by_role("button", name=name, exact=True).click()


def _release(held):
    for route in held:
        route.fulfill(
            json={
                "agent_id": "default",
                "chat": {
                    "id": SWITCH_B,
                    "session_id": SWITCH_B,
                    "channel": "console",
                    "user_id": "admin",
                    "name": "Switch target B",
                },
            }
        )


def _pending(page):
    page.wait_for_function("window.targetHeld")
    expect(
        page.get_by_role("status").filter(
            has_text="Switch target B",
        )
    ).to_be_visible()
    expect(page.locator(EDITOR)).to_have_count(0)


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("running", [False, True])
def test_next_switch_cancel(page, compact, running):
    held, sent, _ = _open(page, running, compact=compact)
    editor = page.locator(EDITOR).first
    editor.fill("keep this")
    _choose(page, compact=compact)
    _pending(page)
    page.keyboard.press("Enter")
    page.get_by_role("button", name="Cancel", exact=True).click()
    _release(held)
    expect(editor).to_have_text("keep this")
    expect(page).to_have_url(re.compile(CHAT_ID + "$"))
    assert not sent


@pytest.mark.parametrize("failures", [0, 1, 2])
@pytest.mark.parametrize("running", [False, True])
def test_next_switch_retry(page, failures, running):
    held, sent, _ = _open(page, running, failures)
    _choose(page)
    for _ in range(failures):
        expect(page.get_by_role("alert")).to_be_visible()
        page.get_by_role("button", name="Retry", exact=True).click()
    _pending(page)
    _release(held)
    expect(page.locator(SCROLL).get_by_text("Target history")).to_be_visible()
    expect(page.locator(EDITOR).first).to_be_editable()
    expect(page.get_by_role("alert")).to_have_count(0)
    assert not sent


@pytest.mark.parametrize("destination", ["c", "new", "settings"])
def test_next_abandon(page, destination):
    held, sent, _ = _open(page)
    _choose(page)
    _pending(page)
    if destination == "c":
        _choose(page, "Switch target C")
        expect(page).to_have_url(re.compile(SWITCH_C + "$"))
    elif destination == "new":
        page.get_by_role("button", name="New task", exact=True).first.click()
        expect(page).to_have_url(re.compile("/chat$"))
    else:
        _choose(page, "Settings")
        panel = page.get_by_role("dialog", name="Settings")
        panel.get_by_role("button", name="Settings", exact=True).click()
        expect(page.get_by_role("navigation", name="Settings")).to_be_visible()
    url = page.url
    _release(held)
    page.wait_for_load_state("networkidle")
    assert page.url == url and not sent


def test_next_back(page):
    held, sent, _ = _open(page)
    _choose(page)
    _pending(page)
    page.go_back()
    _release(held)
    editor = page.locator(EDITOR).first
    expect(editor).to_be_editable()
    editor.fill("after back")
    expect(editor).to_have_text("after back")
    with page.expect_response(
        lambda response: urlsplit(response.url).path == "/api/console/chat"
    ):
        editor.press("Enter")
    assert [body["session_id"] for body in sent] == [CHAT_ID]
    page.evaluate("window.targetHeld = false")
    _choose(page)
    page.wait_for_function("window.targetHeld")
    expect(
        page.get_by_role("status").filter(
            has_text="Switch target B",
        )
    ).to_be_visible()
    _release(held[1:])
    expect(page.locator(SCROLL).get_by_text("Target history")).to_be_visible()


@pytest.mark.parametrize("running", [False, True])
def test_next_keyboard(page, running):
    _open(page, running)
    region = page.locator(SCROLL)
    message = region.get_by_text("history message 1", exact=True)
    expect(message).to_be_in_viewport()
    message.click()
    expect(region).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(region).not_to_be_focused()
    page.keyboard.press("Tab")
    expect(region).to_be_focused()
    expect(region).to_have_css("outline-style", "solid")
    top = region.evaluate("el => el.scrollTop")
    page.keyboard.press("PageUp")
    assert region.evaluate("el => el.scrollTop") < top
    page.keyboard.press("PageDown")
    message.dblclick()
    assert page.evaluate("window.getSelection().toString().trim()")
    region.press("Home")
    expect(region).to_have_js_property("scrollTop", 0)
    region.press("End")
    expect(message).to_be_in_viewport()


def test_next_old_window(page):
    _open(page)
    page.get_by_role("button", name="User message directory").click()
    page.get_by_role("button", name="history message 62").click()
    region = page.locator(SCROLL)
    expect(region.get_by_text("history message 62")).to_be_in_viewport()
    assert region.evaluate("e => e.scrollHeight > e.clientHeight")
    region.evaluate("e => e.scrollTop = e.scrollHeight")
    page.get_by_role("button", name="Back to latest messages").click()
    expect(
        region.get_by_text("history message 1", exact=True)
    ).to_be_in_viewport()


def _grow(region):
    region.evaluate("""e => {
        const more = document.createElement("p");
        more.style.height = "350px";
        more.textContent = "Streamed content";
        e.firstElementChild.append(more);
    }""")


def test_next_live_arrow(page):
    _open(page, running=True)
    region = page.locator(SCROLL)
    region.focus()
    top = region.evaluate("e => e.scrollTop")
    page.keyboard.press("ArrowUp")
    _grow(region)
    expect(
        page.get_by_role(
            "button",
            name="Back to latest messages",
        )
    ).to_be_visible()
    assert region.evaluate("e => e.scrollTop") < top - 24


@pytest.mark.parametrize("composer", [False, True])
def test_next_older_focus(page, composer):
    _, _, reads = _open(page, running=True, older=True)
    region = page.locator(SCROLL)
    editor = page.locator(EDITOR).first
    if composer:
        editor.fill("typing")
        region.evaluate("e => e.scrollTop = 0")
    else:
        region.press("Home")
    expect(region.get_by_text("history message 48")).to_be_visible()
    assert ["prior"] in reads
    if composer:
        expect(editor).to_be_focused()
        expect(editor).to_have_text("typing")
    else:
        expect(region).to_be_focused()
        top = region.evaluate("e => e.scrollTop")
        page.keyboard.press("PageUp")
        assert region.evaluate("e => e.scrollTop") < top


def test_next_copy_end(page):
    _open(page, running=True)
    region = page.locator(SCROLL)
    first = region.locator("[data-conversation-anchor]").first
    first.hover()
    copy = first.get_by_role("button", name="Copy", exact=True)
    copy.click()
    expect(copy).to_be_focused()
    latest = page.get_by_role("button", name="Back to latest messages")
    expect(latest).to_be_visible()
    page.keyboard.press("End")
    expect(latest).to_be_hidden()
    _grow(region)
    page.wait_for_function(
        "e => e.scrollHeight - e.clientHeight - e.scrollTop < 2",
        arg=region.element_handle(),
    )
    expect(latest).to_be_hidden()


def test_next_tool_end(page):
    _open(page, running=True)
    region = page.locator(SCROLL)
    region.evaluate("""e => {
        const output = document.createElement("pre");
        output.tabIndex = 0;
        output.dataset.toolScroll = "";
        output.style.cssText = "height:120px;overflow:auto";
        output.textContent = "line\\n".repeat(120);
        e.firstElementChild.prepend(output);
    }""")
    output = region.locator("[data-tool-scroll]").first
    output.focus()
    top = region.evaluate("e => e.scrollTop")
    page.keyboard.press("End")
    page.wait_for_function(
        "e => e.scrollHeight - e.clientHeight - e.scrollTop < 2",
        arg=output.element_handle(),
    )
    assert region.evaluate("e => e.scrollTop") == top


@pytest.mark.parametrize("new", [False, True])
def test_next_late_submission(page, new):
    held, sent, _ = _open(page, new=new, native=not new)
    pending = []

    def hold(route):
        if new and route.request.method != "POST":
            route.fallback()
            return
        pending.append(route)
        page.evaluate("window.requestHeld = true")

    pattern = r"/api/chats(?:\?|$)" if new else rf"/chats/{CHAT_ID}/thinking"
    page.route(re.compile(pattern), hold)
    editor = page.locator(EDITOR).first
    editor.fill("Not yet sent")
    editor.press("Enter")
    page.wait_for_function("window.requestHeld")
    _choose(page)
    _pending(page)
    if not new:
        page.get_by_role("button", name="Cancel", exact=True).click()
    for route in pending:
        response = {"provider_id": "openai", "model": "gpt-4"}
        if new:
            response = {
                **route.request.post_data_json,
                "id": SWITCH_C,
                "name": "Allocation",
                "status": "idle",
            }
        route.fulfill(json=response)
    _release(held)
    if new:
        expect(
            page.locator(SCROLL).get_by_text("Target history")
        ).to_be_visible()
        expect(page).to_have_url(re.compile(SWITCH_B + "$"))
    else:
        expect(editor).to_have_text("Not yet sent")
    assert not sent


def test_next_draft_keyup_before_selectionchange(page):
    _open(page, new=False)
    editor = page.locator(EDITOR).first
    editor.fill("draft 中文 123")
    saved = editor.evaluate(
        """root => {
            const node = root.querySelector('[data-lexical-text]').firstChild;
            document.getSelection().setBaseAndExtent(node, 12, node, 10);
            root.dispatchEvent(new KeyboardEvent('keyup', {
                key: 'ArrowLeft', shiftKey: true, bubbles: true
            }));
            const key = Object.keys(sessionStorage).find(
                k => k.startsWith('qwenpaw_next_input:')
            );
            return JSON.parse(sessionStorage.getItem(key));
        }""",
    )
    assert saved == {"text": "draft 中文 123", "start": 10, "end": 12}


@pytest.mark.parametrize("new", [False, True])
def test_next_draft_refresh(page, new):
    held, sent, _ = _open(page, new=new)
    editor = page.locator(EDITOR).first
    editor.fill("draft 中文 123")
    editor.press("End")
    editor.press("Shift+ArrowLeft")
    editor.press("Shift+ArrowLeft")
    page.reload()
    expect(editor).to_have_text("draft 中文 123")
    expect(page.locator("textarea").first).to_have_js_property(
        "selectionStart",
        10,
    )
    expect(page.locator("textarea").first).to_have_js_property(
        "selectionEnd",
        12,
    )
    _choose(page)
    _pending(page)
    page.get_by_role("button", name="Cancel", exact=True).click()
    _release(held)
    expect(editor).to_have_text("draft 中文 123")
    page.get_by_role("button", name="New task", exact=True).first.click()
    expect(editor).to_have_text("")
    assert not sent


@pytest.mark.parametrize(
    "compact,locale,dark",
    [
        (False, "en", False),
        (True, "zh", True),
        (True, "en", False),
        (False, "zh", True),
    ],
)
def test_next_steer_directory(page, compact, locale, dark):
    _, sent, _ = _open(
        page,
        compact=compact,
        steer=True,
        locale=locale,
        dark=dark,
    )
    assert (
        page.evaluate(
            "document.documentElement.classList.contains('dark-mode')"
        )
        is dark
    )
    zh = locale == "zh"
    if compact:
        more = "更多对话操作" if zh else "More conversation actions"
        page.get_by_role("button", name=more, exact=True).click()
    title = "用户消息目录" if zh else "User message directory"
    page.get_by_role("button", name=title, exact=True).click()
    entry = page.get_by_role("button", name=re.compile("Extra instruction"))
    expect(entry).to_have_count(1)
    expect(entry).to_contain_text("用户修正" if zh else "User correction")
    expect(entry.locator("time")).to_have_count(1)
    entry.click()
    expect(
        page.locator(SCROLL).get_by_text("Extra instruction")
    ).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not sent


@pytest.mark.parametrize("new,width", [(True, 390), (False, 320)])
def test_next_mobile_rail_during_resize(page, new, width):
    _open(page, new=new)
    page.set_viewport_size({"width": 930, "height": 550})
    editor = page.locator(EDITOR).first
    editor.fill("resize draft")
    mic = page.locator('button[aria-keyshortcuts*="Shift+M"]').first
    expect(mic).to_be_visible()
    page.wait_for_function("""
        () => document.querySelector('[data-sidebar-placement]')
            .parentElement.clientWidth === 280
    """)
    expect(page.get_by_role("button", name="Send", exact=True)).to_be_visible()
    # Arm before resizing so the first frame cannot escape the check.
    page.evaluate("""
        () => {
            const frames = window.railFrames = [];
            const rail = document.querySelector('[data-sidebar-placement]')
                .parentElement;
            const hit = el => {
                const r = el.getBoundingClientRect();
                return el.contains(document.elementFromPoint(
                    r.x + r.width / 2, r.y + r.height / 2
                ));
            };
            function sample() {
                const mic = document.querySelector(
                    'button[aria-keyshortcuts*="Shift+M"]'
                );
                const send = document.querySelector(
                    'button[aria-label="Send"]'
                );
                frames.push([
                    rail.clientWidth,
                    mic.getBoundingClientRect().right <=
                        send.getBoundingClientRect().left,
                    hit(mic), hit(send),
                    document.documentElement.scrollWidth <= innerWidth,
                ]);
                if (frames.length < 12) requestAnimationFrame(sample);
            }
            matchMedia('(max-width: 768px)').addEventListener(
                'change', () => requestAnimationFrame(sample), {once: true}
            );
        }
    """)
    page.set_viewport_size({"width": width, "height": 550})
    page.wait_for_function("window.railFrames.length === 12")
    frames = page.evaluate("window.railFrames")
    assert frames == [[56, True, True, True, True]] * 12
    expect(editor).to_be_focused()
    expect(editor).to_have_text("resize draft")


def test_next_recording_with_long_plugin_button(page):
    page.add_init_script("""
        navigator.mediaDevices.getUserMedia = async () => {
            const context = new AudioContext();
            return context.createMediaStreamDestination().stream;
        };
    """)
    _open(page)
    page.route(
        "**/workspace/transcription-provider-type",
        lambda route: route.fulfill(
            json={"transcription_provider_type": "server"},
        ),
    )
    page.reload()
    editor = page.locator(EDITOR).first
    editor.fill("draft")
    page.evaluate("""
        () => QwenPaw.chat.sender.renderControl("test", "send", props => ({
            ...props.defaultControl,
            props: {
                ...props.defaultControl.props,
                className: undefined,
                children: "Send a message with a very long extension label"
            }
        }))
    """)
    send = page.locator('[data-composer-control="send"] button')
    expect(send).to_be_visible()
    mic = page.locator('button[aria-keyshortcuts*="Shift+M"]').first
    mic.click()
    cancel = page.get_by_role("button", name="Cancel voice input")
    expect(cancel).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 650})
    page.evaluate("""
        async () => {
            await new Promise(requestAnimationFrame);
            await Promise.allSettled(document.getAnimations()
                .filter(a => a.effect.getTiming().iterations !== Infinity)
                .map(a => a.finished));
        }
    """)
    status = page.get_by_text("Recording", exact=True)
    expect(status).to_be_visible()
    assert status.evaluate(
        "e => e.offsetHeight <= parseFloat(getComputedStyle(e).lineHeight) + 1",
    )
    # The sidebar also moves during resize. Wait for actionability before
    # checking that the toolbar stays stable across successive frames.
    cancel.click(trial=True)
    assert cancel.evaluate(
        """async button => {
            const positions = new Set();
            for (let frame = 0; frame < 6; frame++) {
                await new Promise(requestAnimationFrame);
                positions.add(button.getBoundingClientRect().x);
            }
            return positions.size === 1;
        }""",
    )
    box = cancel.bounding_box()
    assert box["x"] + box["width"] <= send.bounding_box()["x"]
    cancel.click()
    expect(editor).to_have_text("draft")
