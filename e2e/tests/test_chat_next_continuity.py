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
    short_history=False,
    channel="console",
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
    held, submissions, _ = _switch_fixture(page, running, channel=channel)
    page.route(
        "**/api/profile/avatars",
        lambda r: r.fulfill(
            json={"selected": None, "history": []},
        ),
    )
    reads = []
    messages = _chat_history()["messages"]
    if short_history:
        page.route(
            "**/api/console/chat/queue/**", lambda r: r.fulfill(json=[]),
        )
        messages = [
            {"id": f"user-{i}", "role": "user", "content": f"Question {i}"}
            for i in range(1, 61)
        ]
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
        if short_history:
            after = parse_qs(url.query).get("after_message_id")
            index = int(before[0].split("-")[1]) if before else 60
            if after:
                index = int(after[0].split("-")[1]) + 1
            reads.append(index)
            rows = []
            if index <= 60:
                rows = [
                    messages[index - 1],
                    {
                        "id": f"answer-{index}",
                        "role": "assistant",
                        "content": f"Answer {index}" + " detail" * 32,
                    },
                ]
            route.fulfill(
                json={
                    "messages": rows,
                    "has_more": not after and index > 1,
                    "next_before": (
                        f"anchor-{index - 1}" if not after and index > 1
                        else None
                    ),
                    "snapshot": "snapshot",
                },
            )
            return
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

        page.route(re.compile(r"/api/console/chat(?:\?|$)"), reconnect)
        page.route(
            re.compile(r"/api/chats/[^/]+/status(?:\?|$)"),
            lambda r: r.fulfill(json={"status": "running"}),
        )
    suffix = "" if new else f"/{CHAT_ID}"
    page.goto(f"{config.server.base_url}/chat{suffix}")
    page.set_default_timeout(8000)
    expect(page.locator(EDITOR).first).to_be_visible(timeout=20000)
    return held, submissions, reads


@pytest.mark.ui_smoke
@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("saved", [False, True], ids=["default", "saved"])
def test_next_user_message_folds_only_after_six_rendered_lines(
    page, compact, saved,
):
    page.set_viewport_size({"width": 390 if compact else 1366, "height": 705})
    _switch_fixture(page)
    if saved:
        page.add_init_script(
            "localStorage.setItem('qwenpaw_conversation_version', 'next');",
        )
    page.add_init_script("""
        localStorage.setItem("qwenpaw_auth_token", "switch-smoke-token");
        localStorage.setItem("language", "en");
    """)
    six, seven = [
        "\n".join(f"Line {i}" for i in range(1, count + 1))
        for count in (6, 7)
    ]
    page.route(
        re.compile(rf"/api/chats/{CHAT_ID}/messages(?:\?|$)"),
        lambda route: route.fulfill(json={
            "messages": [
                {"id": "six", "role": "user", "content": six},
                {"id": "seven", "role": "user", "content": seven},
            ],
            "has_more": False,
        }),
    )
    page.goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    six_row = page.locator('[data-message-id="six"] [data-user-text]')
    seven_row = page.locator('[data-message-id="seven"] [data-user-text]')
    expect(six_row).to_be_visible(timeout=20000)
    expect(six_row.locator("br")).to_have_count(5)
    six_expand = six_row.get_by_role("button", name="Expand message")
    expect(six_expand).to_have_count(0)
    expand = seven_row.get_by_role("button", name="Expand message")
    expect(expand).to_have_attribute("aria-expanded", "false")
    expand.press("Enter")
    collapse = seven_row.get_by_role("button", name="Collapse message")
    expect(collapse).to_be_visible()
    assert seven_row.locator("p").inner_text() == seven


@pytest.mark.ui_smoke
def test_next_message_width_alignment(page):
    """Keep the reading column and composer aligned with navigation."""
    _open(page)
    page.set_viewport_size({"width": 1920, "height": 960})
    expect(page.locator('[data-wide] nav[data-compact="false"]')).to_be_visible()
    widths = []
    for mode in ("standard", "wide", "full"):
        page.evaluate(
            """mode => {
                localStorage.setItem("qwenpaw_chat_width", mode);
                localStorage.setItem("qwenpaw_chat_wide_mode",
                    String(mode !== "standard"));
                dispatchEvent(new Event("qwenpaw:chat-wide-mode-change"));
            }""",
            mode,
        )
        root = page.locator(f'[data-wide][data-width="{mode}"]')
        expect(root).to_be_visible()
        bounds = root.evaluate(
            """root => {
                const box = e => e.getBoundingClientRect();
                const composer = box([...root.children].find(
                    e => e.querySelector('[contenteditable="true"]')
                ));
                const text = box(root.querySelector("[data-user-text]"));
                const column = box(root.querySelector(
                    "[data-code-scroll-root] > div"
                ));
                return [composer.left, composer.right, text.right,
                    column.left, column.right, box(root.querySelector("nav")).left];
            }""",
        )
        left, right, bubble, start, end, nav = bounds
        assert abs(start - left) <= 1
        assert abs(end - right) <= 1
        assert abs(bubble - right) <= 1
        assert nav > end
        widths.append(right - left)
    assert widths[0] < widths[1] < widths[2]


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


@pytest.mark.ui_smoke
@pytest.mark.parametrize(
    "width,height,zh",
    [
        (1366, 504, False),
        (1366, 508, False),
        (1366, 768, True),
        (390, 740, True),
    ],
)
def test_next_history_button_targets(page, width, height, zh):
    _, _, reads = _open(
        page,
        short_history=True,
        native=True,
        locale="zh" if zh else "en",
        dark=zh,
    )
    page.set_viewport_size({"width": width, "height": height})

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    if width < 600:
        button("更多对话操作").click()
    title = "用户消息目录" if zh else "User message directory"
    page.get_by_role("button", name=title).click()
    page.get_by_role("button", name=re.compile(r"Question 1$")).click()
    region = page.locator(SCROLL)
    first = region.get_by_text("Question 1", exact=True)
    expect(first).to_be_in_viewport()
    newer = button("加载较新消息" if zh else "Load newer messages")
    latest = button("回到最新消息" if zh else "Back to latest messages")
    expect(newer).to_be_enabled()
    expect(latest).to_be_visible()
    page.set_viewport_size({"width": width, "height": height + 4})
    page.set_viewport_size({"width": width, "height": height})
    # Avoid locator.click() auto-scrolling the covered target to safety.
    newer.evaluate("""e => {
        const root = e.closest('[data-code-scroll-root]');
        const bottom = root.getBoundingClientRect().bottom;
        const diff = e.getBoundingClientRect().bottom - bottom;
        if (diff > 0) root.scrollTop += Math.ceil(diff);
    }""")
    expect(newer).to_be_in_viewport(ratio=0.99)
    box = newer.bounding_box()
    gap = latest.bounding_box()["y"] - box["y"] - box["height"]
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2
    hit = newer.evaluate(
        "(e, p) => e.contains(document.elementFromPoint(...p))", [x, y]
    )
    count = len(reads)
    with page.expect_response("**/messages?*"):
        page.mouse.click(x, y)
    assert gap >= 0 and hit, (gap, hit, reads)
    assert reads[count] == reads[count - 1] + 1
    next_question = region.get_by_text(f"Question {reads[count]}", exact=True)
    expect(next_question).to_be_attached()
    expect(latest).to_be_enabled()
    if height <= 508:
        assert reads[count] == 2
        expect(first).to_be_attached()
    if zh:
        latest.focus()
        expect(latest).to_be_focused()
        latest.press("Enter")
    else:
        latest.click()
    expect(region.get_by_text("Question 60")).to_be_in_viewport()
    expect(newer).to_have_count(0)


@pytest.mark.ui_smoke
def test_next_history_paging_exhausted(page):
    _, _, reads = _open(page, short_history=True, native=True)
    page.set_viewport_size({"width": 1366, "height": 504})
    region = page.locator(SCROLL)
    # Start outside the latest window so 59 is an anchor, not a prepend.
    directory = page.get_by_role("button", name="User message directory")
    directory.click()
    page.get_by_role("button", name=re.compile(r"Question 1$")).click()
    expect(region.get_by_text("Question 1", exact=True)).to_be_in_viewport()
    directory.click()
    page.get_by_role("button", name=re.compile(r"Question 59$")).click()
    expect(region.get_by_text("Question 59")).to_be_in_viewport()
    newer = page.get_by_role("button", name="Load newer messages")
    newer.click()
    expect(region.get_by_text("Question 60")).to_be_attached()
    newer.click()
    expect(newer).to_have_count(0)
    assert reads[-3:] == [59, 60, 61]
    latest = page.get_by_role("button", name="Back to latest messages")
    latest.click()
    expect(region.get_by_text("Question 60")).to_be_in_viewport()
    expect(latest).to_have_count(0)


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


@pytest.mark.ui_smoke
@pytest.mark.parametrize(
    "scenario",
    ["reload", "missing", "new-draft", "editing", "rejected", "offline"],
)
def test_next_queue_retry_identity(page, scenario):
    _open(page, native=True)
    editor = page.locator(EDITOR).first
    posted = []
    texts = []
    held = []
    lookups = []
    accepted = {"disposition": "followup_queued", "status": "completed"}

    def submit(route):
        body = route.request.post_data_json
        posted.append(body["input_id"])
        texts.append(body["input"][0]["content"][0]["text"])
        if len(posted) == 1:
            # The client cannot tell whether A was admitted.
            route.abort()
        elif len(posted) == 2 and scenario in (
            "editing", "rejected", "offline",
        ):
            held.append(route)
        else:
            route.fulfill(json=accepted)

    def receipts(route):
        ids = route.request.post_data_json
        lookups.extend(ids)
        route.fulfill(
            json=[
                None if scenario == "missing" and len(posted) == 1
                else accepted
                for _ in ids
            ],
        )

    page.route("**/api/console/chat/input", submit)
    page.route("**/api/console/chat/queue/*", lambda r: r.fulfill(json=[]))
    page.route("**/api/console/chat/queue/*/receipts", receipts)
    editor.fill("Queue A")
    with page.expect_event(
        "requestfailed",
        lambda r: r.url.endswith("/input"),
    ):
        editor.press("Control+Enter")
    expect(editor).to_have_text("Queue A")
    send = page.get_by_role("button", name="Send", exact=True)
    expect(send).to_be_enabled()
    if scenario in ("reload", "missing"):
        page.reload()
        expect(editor).to_have_text("Queue A")
    elif scenario == "new-draft":
        editor.fill("Queue B")
        editor.press("Control+Enter")
        expect(editor).to_have_text("")
        editor.fill("Queue A")
    else:
        editor.fill("Queue B")
        with page.expect_request("**/api/console/chat/input"):
            editor.press("Control+Enter")
        editor.fill("Queue A")
        expect(send).to_be_disabled()
        if scenario == "offline":
            held[0].abort()
        elif scenario == "rejected":
            held[0].fulfill(
                json={"disposition": "rejected", "status": "failed"},
            )
        else:
            held[0].fulfill(json=accepted)
        expect(send).to_be_enabled()
        expect(editor).to_have_text("Queue A")
    editor.press("Control+Enter")
    expect(editor).to_have_text("")
    if scenario == "reload":
        assert len(posted) == 1
        assert posted[0] in lookups
    elif scenario == "missing":
        assert len(posted) == 2
        assert posted[0] == posted[1]
        assert posted[0] in lookups
    elif scenario in ("rejected", "offline"):
        assert texts == ["Queue A", "Queue B"]
        assert posted[0] in lookups
    else:
        assert texts == ["Queue A", "Queue B", "Queue A"]
        assert len(posted) == len(set(posted)) == 3
        assert posted[0] not in lookups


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


@pytest.mark.parametrize("locale,dark", [("en", False), ("zh", True)])
def test_next_history_groups_process_and_restores_tool_details(
    page, locale, dark, tmp_path,
):
    _open(page, native=True, locale=locale, dark=dark)
    position = {"turn_id": "timed-turn", "turn_seq": 1}
    messages = [
        {
            "id": "reason",
            "role": "assistant",
            "type": "reasoning",
            "status": "completed",
            "content": "thinking",
            "metadata": {
                "qwenpaw_transcript_position": {**position, "ordinal": 1},
                "qwenpaw_turn_duration_ms": 9000,
                "qwenpaw_turn_state": {"status": "completed"},
            },
        },
        {
            "id": "tool-result",
            "role": "tool",
            "type": "plugin_call_output",
            "status": "completed",
            "content": [{"type": "data", "data": {
                "name": "search", "call_id": "call", "output": "result",
                "provider_type": "commandExecution", "duration_ms": 2300,
            }}],
            "metadata": {
                "qwenpaw_transcript_position": {**position, "ordinal": 2},
            },
        },
    ]
    instance = "detached-instance"
    for ordinal, kind in enumerate(("plugin_call", "plugin_call_output"), 3):
        output = kind.endswith("_output")
        metadata = {
            "qwenpaw_transcript_position": {**position, "ordinal": ordinal},
        }
        if output:
            metadata["qwenpaw_offload_instance_id"] = instance
        data = {"name": "execute_shell_command", "call_id": "detached"}
        data.update({"state": "success"} if output else {
            "arguments": {"title": "Detached command"},
        })
        messages.append({
            "id": kind,
            "role": "tool" if output else "assistant",
            "type": kind,
            "status": "completed",
            "content": [{"type": "data", "data": data}],
            "metadata": metadata,
        })
    done = False
    info = {
        "agent_id": "default",
        "chat_id": CHAT_ID,
        "session_id": CHAT_ID,
        "instance_id": instance,
        "tool_call_id": "detached",
        "tool_name": "execute_shell_command",
        "status": "offloaded",
        "offload_reason": "user",
        "offload_remaining": None,
        "kill_remaining": 60,
        "started_at": 10,
        "elapsed": 2,
    }
    page.route(f"**/api/tool-calls/{CHAT_ID}?*", lambda route: route.fulfill(
        json={"items": [] if done else [info]},
    ))
    page.route(
        f"**/api/tool-calls/{CHAT_ID}/detached?*",
        lambda route: route.fulfill(json={
            **info,
            "status": "completed",
            "end_state": "success",
            "elapsed": 32.4,
        }),
    )
    page.route(
        re.compile(rf"/api/chats/{CHAT_ID}/messages(?:\?|$)"),
        lambda route: route.fulfill(json={
            "messages": messages, "snapshot": "timed", "has_more": False,
        }),
    )
    messages.extend([
        {
            "id": "progress",
            "role": "assistant",
            "content": "Collected sources",
            "metadata": {
                "qwenpaw_transcript_position": {**position, "ordinal": 5},
            },
        },
        {
            "id": "answer",
            "role": "assistant",
            "content": "The final answer",
            "metadata": {
                "qwenpaw_transcript_position": {**position, "ordinal": 6},
            },
        },
    ])
    page.reload()
    process = page.locator("details[data-turn-process]")
    summary = process.locator(":scope > summary")
    detached = process.locator("details > summary").filter(
        has_text="Detached command",
    )
    marker = detached.locator('svg[role="img"]')
    expect(process).to_have_count(1)
    expect(summary).to_contain_text(re.compile(r"9\.0\s*[s秒]"))
    expect(detached).not_to_be_visible()
    expect(page.get_by_text("The final answer")).to_be_visible()
    expect(page.get_by_text("Collected sources")).not_to_be_visible()
    page.screenshot(path=tmp_path / "collapsed.png")

    locate_name = "在对话中定位" if locale == "zh" else "Locate in conversation"
    queue = "后台任务" if locale == "zh" else "Background tasks"
    page.get_by_role("button", name=re.compile(rf"{queue} · 1")).click()
    page.get_by_role("button", name=locate_name).click()
    expect(detached).to_be_focused()
    expect(marker).to_have_attribute("data-state", "running")
    expect(page.get_by_text("Collected sources")).to_be_visible()
    expect(detached).not_to_contain_text(re.compile(r"32\.4\s*[s秒]"))
    page.screenshot(path=tmp_path / "expanded-running.png")

    page.set_viewport_size({"width": 390, "height": 650})
    page.emulate_media(reduced_motion="reduce")
    expect(marker).to_be_visible()
    assert detached.evaluate("e => e.getAnimations({subtree:true}).length") == 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    summary.press("Space")
    expect(detached).not_to_be_visible()
    done = True
    expect(marker).to_have_attribute("data-state", "completed")
    summary.press("Enter")
    detached.press("Enter")
    expect(detached.locator("..")).to_contain_text(
        re.compile(r"32\.4\s*[s秒]"),
    )
    search = process.locator("details > summary").filter(has_text="search")
    search.press("Enter")
    expect(search.locator("..")).to_contain_text(re.compile(r"2\.3\s*[s秒]"))
    expect(page.get_by_text("The final answer")).to_be_visible()
    page.screenshot(path=tmp_path / "expanded-finished.png")


@pytest.mark.parametrize("touch", [False, True], ids=["desktop", "touch"])
def test_next_reply_actions_follow_turn_completion(browser, touch, tmp_path):
    position = {"turn_id": "latest-turn", "turn_seq": 2}
    request = {"id": "latest-question", "role": "user", "content": "New task"}
    reasoning = {
        "id": "latest-reasoning", "role": "assistant", "type": "reasoning",
        "status": "completed",
        "content": [{"type": "text", "text": "Working through the request"}],
    }
    answer = {
        "id": "latest-answer", "role": "assistant", "type": "message",
        "status": "completed",
        "content": [{"type": "text", "text": "Fresh answer"}],
    }
    current = [request, reasoning, answer]
    for ordinal, item in enumerate(current):
        item["metadata"] = {
            "qwenpaw_transcript_position": {**position, "ordinal": ordinal},
        }
    previous = [
        {"id": "prior-question", "role": "user", "content": "First task"},
        {
            "id": "prior-answer", "role": "assistant", "content": "Old answer",
            "metadata": {"qwenpaw_transcript_position": {
                "turn_id": "old-turn", "turn_seq": 1, "ordinal": 1,
            }},
        },
    ]
    done = False
    with browser.new_context(has_touch=touch) as context:
        page = context.new_page()
        page.add_init_script(
            "localStorage.setItem('qwenpaw.desktop-mode-hint.dismissed', '1')",
        )
        _open(page, compact=touch, native=True)
        page.route(
            re.compile(rf"/api/chats/{CHAT_ID}/messages(?:\?|$)"),
            lambda route: route.fulfill(json={
                "messages": previous + (current if done else []),
                "snapshot": "reply-actions", "has_more": False,
            }),
        )
        page.reload()
        old_row = page.locator('[data-message-id="prior-answer"]')
        expect(old_row).to_be_visible()
        page.evaluate("""output => {
            const original = window.fetch.bind(window);
            window.fetch = (input, options) => {
                const url = new URL(input, location.href);
                if (url.pathname !== '/api/console/chat' || url.search) {
                    return original(input, options);
                }
                window.testReplyRequestId = JSON.parse(options.body)
                    .input[0].metadata.qwenpaw_client_message_id;
                const header = { object: 'response', id: 'reply-actions' };
                const body = new ReadableStream({ start(controller) {
                    const send = frame => controller.enqueue(new TextEncoder()
                        .encode('data: ' + JSON.stringify(frame) + '\\n\\n'));
                    send({ ...header, status: 'in_progress', output });
                    window.finishTestReply = () => {
                        send({ ...header, status: 'completed' });
                        controller.close();
                    };
                }});
                return Promise.resolve(new Response(body, {
                    headers: {'Content-Type': 'text/event-stream'},
                }));
            };
        }""", current[1:])
        editor = page.locator(EDITOR).first
        editor.fill("New task")
        page.get_by_role("button", name="Send", exact=True).click()

        row = page.locator('[data-kind="response"]').filter(
            has_text="Fresh answer",
        )
        expect(row).to_be_visible()
        summary = row.locator("details[data-turn-process] > summary")
        expect(summary).to_be_visible()
        copy = row.get_by_role("button", name="Copy", exact=True)
        fork = row.get_by_role("button", name="Fork", exact=True)
        more = row.get_by_role("button", name="Message actions", exact=True)
        if touch:
            expect(more).to_be_hidden()
        else:
            old_row.hover()
            expect(old_row.get_by_role("button", name="Copy")).to_have_css(
                "pointer-events", "auto",
            )
            row.hover()
        expect(copy).to_have_count(0)
        expect(fork).to_have_count(0)
        page.screenshot(path=tmp_path / "reply-running.png")
        if not touch:
            summary.focus()
            page.keyboard.press("Tab")
            assert not row.evaluate(
                "el => el.contains(document.activeElement)",
            )
            page.mouse.move(1, 1)

        request_id = page.evaluate("window.testReplyRequestId")
        assert isinstance(request_id, str) and request_id
        request["metadata"]["qwenpaw_client_message_id"] = request_id
        answer["metadata"]["qwenpaw_turn_state"] = {"status": "completed"}
        done = True
        page.evaluate("window.finishTestReply()")
        expect(summary).to_contain_text("Completed")
        if touch:
            expect(more).to_be_visible()
            more.tap()
            expect(copy).to_be_visible()
            expect(fork).to_be_visible()
        else:
            expect(copy).to_have_css("pointer-events", "none")
            row.hover()
            expect(copy).to_have_css("pointer-events", "auto")
            expect(fork).to_have_css("pointer-events", "auto")
            page.screenshot(path=tmp_path / "reply-completed-hover.png")
            page.mouse.move(1, 1)
            expect(copy).to_have_css("pointer-events", "none")
            summary.focus()
            page.keyboard.press("Tab")
            expect(copy).to_be_focused()
            expect(fork).to_have_css("pointer-events", "auto")
        summary.click()
        reasoning_summary = row.locator(
            "details[data-turn-process] details > summary",
        ).filter(has_text="Reasoning")
        expect(reasoning_summary).to_be_visible()
        reasoning_summary.click()
        expect(row.get_by_text("Working through the request")).to_be_visible()


def test_next_model_panel_tracks_bottom_launcher_and_narrow_viewport(page):
    _open(page, native=True)
    editor = page.locator(EDITOR).first
    editor.fill("keep draft")
    model = page.locator('button[data-composer-control="model"]')
    model.click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    assert dialog.get_attribute("aria-modal") != "true"
    assert dialog.bounding_box()["y"] + dialog.bounding_box()["height"] <= (
        model.bounding_box()["y"]
    )
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    expect(model).to_be_focused()
    model.click()
    dialog.get_by_role("button", name="Change model", exact=True).click()
    dialog.get_by_role("button", name="Back", exact=True).click()
    expect(dialog.get_by_role("button", name="Change model")).to_be_visible()
    editor.click(position={"x": 12, "y": 12})
    expect(dialog).not_to_be_visible()
    expect(editor).to_be_focused()
    model.click()
    page.set_viewport_size({"width": 390, "height": 650})
    expect(dialog).to_be_visible()
    expect(dialog).to_have_attribute("aria-modal", "true")
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    expect(editor).to_have_text("keep draft")


def test_legacy_running_keeps_only_one_composer_action(page):
    _switch_fixture(page)
    page.add_init_script("""
        localStorage.setItem('qwenpaw_conversation_version', 'legacy');
        localStorage.setItem('qwenpaw_auth_token', 'switch-smoke-token');
        localStorage.setItem('language', 'en');
    """)
    page.route("**/api/agents", lambda route: route.fulfill(json={
        "agents": [{
            "id": "default", "name": "Default Agent", "backend": "qwenpaw",
            "enabled": True,
        }],
    }))
    held = []

    def hold_response(route):
        held.append(route)
        page.evaluate("window.replyHeldForParity = true")

    page.route("**/api/console/chat**", hold_response)
    page.goto(f"{config.server.base_url}/chat/{CHAT_ID}")
    editor = page.locator(".qwenpaw-sender textarea").first
    editor.fill("question")
    editor.press("Enter")
    page.wait_for_function("window.replyHeldForParity === true")
    editor.fill("")
    actions = page.locator("[data-qwenpaw-composer-submit]")
    expect(actions).to_have_count(1)
    expect(actions).to_have_attribute("aria-label", "Stop generating")
    editor.fill("follow up")
    expect(actions).to_have_count(1)
    arrow = actions.get_by_role("img", name="arrow-up")
    expect(arrow).to_be_visible()
    editor.fill("")
    expect(arrow).to_have_count(0)
    expect(actions).to_have_attribute("aria-label", "Stop generating")
    for route in held:
        route.fulfill(content_type="text/event-stream", body="")


def test_next_running_keeps_stop_beside_send_for_follow_up(page):
    _open(page, running=True, native=True)
    editor = page.locator(EDITOR).first
    stop = page.get_by_role("button", name="Stop", exact=True)
    send = page.get_by_role("button", name="Send", exact=True)
    expect(stop).to_be_visible()
    expect(send).to_have_count(0)
    right = stop.bounding_box()["x"] + stop.bounding_box()["width"]
    editor.fill("follow up")
    expect(send).to_be_enabled()
    expect(stop).to_be_enabled()
    box = send.bounding_box()
    assert abs(box["x"] + box["width"] - right) <= 1
    editor.fill("")
    expect(stop).to_be_enabled()
    expect(send).to_have_count(0)


@pytest.mark.parametrize("locale,dark", [("en", False), ("zh", True)])
def test_next_recording_with_long_plugin_button(page, locale, dark):
    page.add_init_script("""
        navigator.mediaDevices.getUserMedia = () => new Promise(resolve => {
            window.grantTestMicrophone = () => {
                const context = new AudioContext();
                resolve(context.createMediaStreamDestination().stream);
            };
        });
    """)
    _open(page, native=True, locale=locale, dark=dark)
    page.route(
        "**/workspace/transcription-provider-type",
        lambda route: route.fulfill(
            json={"transcription_provider_type": "server"},
        ),
    )
    page.route(
        re.compile(rf"/api/chats/{CHAT_ID}/messages(?:\?|$)"),
        lambda route: route.fulfill(
            json={
                "messages": [
                    {
                        "id": "voice-history",
                        "role": "assistant",
                        "content": "Previous reply",
                        "metadata": {
                            "qwenpaw_turn_usage": {
                                "context_usage": {
                                    "estimated_tokens": 500,
                                    "max_input_length": 2000,
                                    "context_usage_ratio": 0.25,
                                },
                            },
                        },
                    },
                ],
                "has_more": False,
            },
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
    page.set_viewport_size({"width": 320, "height": 650})
    attach_label = "添加附件" if locale == "zh" else "Add attachment"
    expect(page.get_by_label(attach_label, exact=True)).to_be_visible()
    expect(page.locator("button[data-usage-compact]")).to_be_visible()
    mic.focus()
    mic.press("Enter")
    pending_text = (
        "等待麦克风授权"
        if locale == "zh"
        else "Waiting for microphone permission"
    )
    waiting = page.get_by_text(pending_text, exact=True)
    expect(waiting).to_be_visible()
    assert waiting.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.evaluate("window.grantTestMicrophone()")
    cancel_text = "取消语音输入" if locale == "zh" else "Cancel voice input"
    cancel = page.get_by_role("button", name=cancel_text)
    expect(cancel).to_be_visible()
    stop_label = (
        "结束录音并转写" if locale == "zh" else "Stop recording and transcribe"
    )
    stop = page.get_by_role("button", name=stop_label, exact=True)
    recording_text = "录音中" if locale == "zh" else "Recording"
    status = page.get_by_text(recording_text, exact=True)
    for width in (320, 390):
        page.set_viewport_size({"width": width, "height": 650})
        page.evaluate("""
            async () => {
                await new Promise(requestAnimationFrame);
                await Promise.allSettled(document.getAnimations()
                    .filter(a => a.effect.getTiming().iterations !== Infinity)
                    .map(a => a.finished));
            }
        """)
        expect(status).to_be_visible()
        assert status.evaluate(
            """e => {
                const range = document.createRange();
                range.selectNodeContents(e);
                return range.getBoundingClientRect().width
                    <= e.getBoundingClientRect().width + 1;
            }""",
        )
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
        stop_box, cancel_box, send_box = (
            control.bounding_box() for control in (stop, cancel, send)
        )
        assert stop_box["x"] + stop_box["width"] <= cancel_box["x"]
        assert cancel_box["x"] + cancel_box["width"] <= send_box["x"]
        stop.click(trial=True)
        cancel.click(trial=True)
    cancel.click()
    expect(editor).to_have_text("draft")


def test_stop_before_headers_is_bound_to_original_request(page):
    _open(page, native=True)
    held = []
    page.route("**/api/console/chat", lambda route: held.append(route))
    page.route(
        "**/api/console/chat/stop?*",
        lambda route: route.fulfill(json={"stopped": False}),
    )
    editor = page.locator(EDITOR).first
    editor.fill("stop before headers")
    with page.expect_request("**/api/console/chat") as sent:
        editor.press("Enter")
    body = sent.value.post_data_json
    request_id = body["input"][0]["metadata"]["qwenpaw_client_message_id"]
    page.get_by_role("button", name="Stop", exact=True).click()
    with page.expect_request("**/api/console/chat/stop?*") as stopped:
        held[0].fulfill(status=503, json={"detail": "Unavailable"})
    query = parse_qs(urlsplit(stopped.value.url).query)
    assert query["expected_client_message_id"] == [request_id]
    assert query["chat_id"] == [CHAT_ID]


@pytest.mark.parametrize("restore", [False, True])
def test_missing_steer_receipt_after_reload(page, restore):
    _open(page, native=True)
    page.route(
        "**/api/chats/*/status",
        lambda r: r.fulfill(json={"status": "running", "run_id": "run"}),
    )
    page.route("**/api/console/chat/input", lambda r: r.abort())
    page.route(
        "**/api/console/chat/queue/*/receipts",
        lambda r: r.fulfill(json=[None]),
    )
    editor = page.locator(EDITOR).first
    editor.fill("uncertain")
    with page.expect_event(
        "requestfailed", lambda r: r.url.endswith("/input"),
    ):
        editor.press("Enter")
    page.route(
        "**/api/chats/*/status", lambda r: r.fulfill(json={"status": "idle"}),
    )
    page.reload()
    editor.fill("new draft")
    action = "Append text to draft" if restore else "Stop waiting"
    page.get_by_role("button", name=action).click()
    expect(editor).to_contain_text("new draft")
    if restore:
        expect(editor).to_contain_text("uncertain")
    else:
        expect(editor).to_have_text("new draft")
    expect(page.get_by_role("button", name="Send", exact=True)).to_be_enabled()
    editor.fill("")
    page.get_by_role("button", name="Switch to original").click()
    expect(page.locator(".qwenpaw-sender textarea").first).to_be_visible()


@pytest.mark.parametrize("busy", [False, True])
def test_im_delivery_uses_current_channel(page, busy):
    _open(page, native=True, channel="feishu")
    rejected = []
    page.route(
        "**/api/console/chat/input",
        lambda r: rejected.append(r.request.url) or r.abort(),
    )
    status = (
        {"status": "running", "run_id": "other"}
        if busy else {"status": "idle", "private_reply_id": "trusted"}
    )
    page.route(
        "**/api/chats/*/status*",
        lambda r: r.fulfill(json=status),
    )
    editor = page.locator(EDITOR).first
    editor.fill("IM question")
    if busy:
        with page.expect_response("**/status?reply_channel=feishu"):
            editor.press("Enter")
        expect(page.get_by_role("alert").first).to_be_visible()
        expect(editor).to_have_text("IM question")
        assert not rejected
    else:
        with page.expect_request("**/api/console/chat") as sent:
            editor.press("Enter")
        body = sent.value.post_data_json
        assert body["channel"] == "feishu"
        assert body["private_reply_id"] == "trusted"
        assert body["private_reply_question"] == "IM question"
