# -*- coding: utf-8 -*-
"""Opt-in Chromium acceptance. Build Console and install Playwright Chromium.

QWENPAW_CONSOLE_STATIC_DIR="$PWD/console/dist" python -m pytest \
    tests/integration/session_messaging_browser.py
"""

import json
import threading
from http.server import ThreadingHTTPServer

import pytest
from playwright.sync_api import expect, sync_playwright

from helpers import MockLLMHandler, register_mock_provider


@pytest.mark.parametrize("stop_first", [False, True])
def test_new_conversation_runs_server_queue_in_order(app_server, stop_first):
    first_entered = threading.Event()
    release_first = threading.Event()

    class Model(MockLLMHandler):
        def _read_body(self):
            body = super()._read_body()
            messages = body.get("messages", [])
            if (
                body.get("stream")
                and not first_entered.is_set()
                and "Run the initial workflow" in str(messages[-1:])
                and "You generate short titles" not in str(messages[:1])
            ):
                first_entered.set()
                assert release_first.wait(30)
            return body

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        server.response_text = "Queue test answer"
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            register_mock_provider(
                app_server,
                f"http://127.0.0.1:{server.server_port}/v1",
            )
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    context = browser.new_context(
                        locale="en-US",
                        viewport={
                            "width": 390 if stop_first else 1360,
                            "height": 844,
                        },
                        has_touch=stop_first,
                    )
                    page = context.new_page()
                    context.route(
                        "**/*",
                        lambda route: route.continue_()
                        if route.request.url.startswith(
                            app_server.base_url + "/",
                        )
                        else route.abort(),
                    )
                    page.add_init_script(
                        "localStorage.setItem('qwenpaw_conversation_version', 'next')",
                    )
                    page.goto(app_server.base_url + "/chat")
                    editor = page.locator("[data-lexical-editor=true]")
                    editor.fill("Run the initial workflow")
                    with page.expect_response("**/console/chat") as initial:
                        page.get_by_role(
                            "button",
                            name="Send",
                            exact=True,
                        ).click()
                    assert initial.value.ok
                    assert first_entered.wait(10)
                    expect(
                        page.get_by_role("button", name="Add to queue"),
                    ).to_have_count(0)
                    queue = page.get_by_role("list", name="Waiting messages")
                    questions = ("First follow-up", "Second follow-up")
                    for text in (
                        *questions,
                        "Return this follow-up",
                        "Remove this follow-up",
                    ):
                        command = text == questions[0]
                        editor.fill(f"/queue {text}" if command else text)
                        send = page.get_by_role(
                            "button",
                            name="Send",
                            exact=True,
                        )
                        stop = page.get_by_role(
                            "button",
                            name="Stop",
                            exact=True,
                        )
                        expect(stop).to_have_count(1)
                        expect(stop).to_be_enabled()
                        expect(send).to_be_enabled()
                        with page.expect_response(
                            "**/console/chat/input",
                        ) as added:
                            if command:
                                if stop_first:
                                    send.tap()
                                else:
                                    send.click()
                            else:
                                editor.press("Control+Enter")
                        assert (
                            added.value.json()["disposition"]
                            == "followup_queued"
                        )
                        assert added.value.request.post_data_json["input"][0][
                            "content"
                        ] == [{"type": "text", "text": text}]
                        expect(
                            queue.get_by_text(text, exact=True),
                        ).to_be_visible()

                    assert page.evaluate(
                        "document.documentElement.scrollWidth"
                        " <= window.innerWidth",
                    )
                    row = queue.get_by_role("listitem").filter(
                        has_text="Remove this follow-up",
                    )
                    row.get_by_role(
                        "button",
                        name="Delete",
                        exact=True,
                    ).click()
                    expect(row).to_have_count(0)
                    editor.fill("Keep my draft")
                    returned = queue.get_by_role("listitem").filter(
                        has_text="Return this follow-up",
                    )
                    returned.get_by_role(
                        "button",
                        name="Return to draft",
                        exact=True,
                    ).click()
                    expect(returned).to_have_count(0)
                    expect(editor).to_contain_text("Keep my draft")
                    expect(editor).to_contain_text("Return this follow-up")
                    editor.fill("")
                    expect(queue.get_by_role("listitem")).to_have_count(2)
                    chat_id = added.value.json()["session_id"]
                    toggle = page.get_by_role(
                        "button",
                        name="Message Queue 2",
                        exact=True,
                    )
                    toggle.click()
                    expect(toggle).to_have_attribute("aria-expanded", "false")
                    if stop_first:
                        editor.fill("Unsent draft")
                        with page.expect_response("**/chat/stop*") as stopped:
                            page.get_by_role(
                                "button",
                                name="Stop",
                                exact=True,
                            ).tap()
                        assert stopped.value.json()["stopped"]
                        expect(editor).to_have_text("Unsent draft")
                    release_first.set()
                    if stop_first:
                        peer = context.new_page()
                        peer.goto(f"{app_server.base_url}/chat/{chat_id}")
                        expect(
                            peer.get_by_role(
                                "button",
                                name="Message Queue 2",
                                exact=True,
                            ),
                        ).to_have_attribute("aria-expanded", "true")
                        expect(
                            peer.get_by_text("Paused", exact=True),
                        ).to_have_count(1)
                        expect(
                            peer.get_by_role(
                                "listitem",
                                name="Paused",
                                exact=True,
                            ),
                        ).to_have_count(2)
                        peer.get_by_role(
                            "button",
                            name="Resume queue",
                            exact=True,
                        ).click()
                    for question in questions:
                        expect(
                            page.get_by_text(question, exact=True),
                        ).to_be_visible(timeout=20000)
                    expect(
                        page.get_by_role(
                            "button",
                            name="Message Queue",
                        ),
                    ).to_have_count(0, timeout=20000)
                    expect(queue).to_have_count(0, timeout=20000)
                    page.wait_for_function(
                        """async ({ chatId, questions }) => {
                          const response = await fetch(`/api/chats/${chatId}`);
                          const history = await response.text();
                          const [first, second] = questions.map((text) => history.indexOf(text));
                          return first !== -1 && first < second && !history.includes('Remove this follow-up');
                        }""",
                        arg={"chatId": chat_id, "questions": questions},
                    )
                finally:
                    browser.close()
        finally:
            release_first.set()
            server.shutdown()
            worker.join()


@pytest.mark.parametrize("during_generation", [False, True])
def test_two_send_now_clicks_reach_the_successor_in_order(
    app_server,
    during_generation,
):
    entered = threading.Event()
    release = threading.Event()
    calls = []

    class Model(MockLLMHandler):
        def _read_body(self):
            body = super()._read_body()
            if body.get("stream") and "You generate short titles" not in str(
                body["messages"][0],
            ):
                calls.append(json.dumps(body["messages"], ensure_ascii=False))
                entered.set()
                assert release.wait(30)
            return body

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        answer = "Dinner recommendation"
        hidden = "internal retrieval checkpoint"
        example = "⟦literal⟧"
        server.response_text = f"{answer}\n\n```txt\n{example}\n```\n⟦ {hidden} ⟦x⟧ private tail ⟧"
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            register_mock_provider(
                app_server,
                f"http://127.0.0.1:{server.server_port}/v1",
            )
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    args=["--use-mock-keychain", "--password-store=basic"],
                )
                try:
                    page = browser.new_page(
                        locale="en-US",
                        viewport={
                            "width": 390 if during_generation else 1360,
                            "height": 844,
                        },
                        has_touch=during_generation,
                    )
                    page.route(
                        "**/*",
                        lambda route: route.continue_()
                        if route.request.url.startswith(
                            app_server.base_url + "/",
                        )
                        else route.abort(),
                    )
                    page.goto(app_server.base_url + "/chat")
                    composer = page.locator("textarea.qwenpaw-sender-input")
                    composer.fill("Review stocks")
                    with page.expect_response("**/console/chat") as first:
                        composer.press("Enter")
                    run_id = first.value.headers["x-qwenpaw-run-id"]
                    assert entered.wait(5)
                    expect(composer).to_have_value("")
                    for question in ("Choose dinner", "Vegetarian only"):
                        command = (
                            during_generation and question == "Choose dinner"
                        )
                        draft = f"/queue {question}" if command else question
                        composer.fill(draft)
                        expect(
                            page.get_by_role(
                                "button",
                                name="Stop generating",
                                exact=True,
                            ),
                        ).to_be_enabled()
                        shortcut = "Enter" if command else "Control+Enter"
                        with page.expect_response("**/chat/input") as added:
                            composer.press(shortcut)
                        expect(composer).to_have_value("")
                        assert (
                            added.value.json()["disposition"]
                            == "followup_queued"
                        )

                    buttons = page.get_by_role(
                        "button",
                        name="Send now",
                        exact=True,
                    )
                    expect(buttons).to_have_count(2)
                    selections = []
                    page.on(
                        "response",
                        lambda r: selections.append(r)
                        if "/resume?" in r.url
                        else None,
                    )
                    if during_generation:
                        entered.clear()
                        # Wait for the browser to attach, not just poll status.
                        with page.expect_response(
                            lambda r: "/console/chat?" in r.url
                            and "materialized_replay=1" in r.url
                            and r.ok
                            and r.headers.get("x-qwenpaw-run-id")
                            not in (None, run_id),
                        ) as attached:
                            buttons.first.tap()
                        assert entered.wait(5)
                        expect(buttons).to_have_count(1)
                        with page.expect_response("**/resume?*"):
                            buttons.tap()
                        successor = selections[0].json()["run_id"]
                        assert (
                            attached.value.headers["x-qwenpaw-run-id"]
                            == successor
                        )
                        assert successor in selections[1].url
                    else:
                        with page.expect_response(
                            lambda r: len(selections) == 2,
                        ):
                            buttons.evaluate_all(
                                "rows => rows.forEach(row => row.click())",
                            )
                        assert all(run_id in r.url for r in selections)
                    assert all(r.ok for r in selections)
                    release.set()
                    expect(
                        page.get_by_text(answer).last,
                    ).to_be_visible(timeout=15000)
                    for reload in (False, True):
                        if reload:
                            page.reload()
                            expect(
                                page.get_by_text(answer).last,
                            ).to_be_visible()
                        expect(page.locator("body")).not_to_contain_text(
                            hidden,
                        )
                        expect(page.locator("body")).to_contain_text(example)
                        expect(
                            page.get_by_text("Canceled by user; no reply"),
                        ).to_have_count(0)
                        for question in ("Choose dinner", "Vegetarian only"):
                            # The history window keeps the SDK list mounted but hidden.
                            bubble = page.locator(
                                ".qwenpaw-bubble-list:visible",
                            ).get_by_text(
                                question,
                                exact=True,
                            )
                            expect(bubble).to_have_count(1)
                            bubble.scroll_into_view_if_needed()
                            expect(bubble).to_be_visible()
                    # The UI also hides headlines for older servers. Check
                    # the restored wire payload independently of rendering.
                    chat_id = added.value.json()["session_id"]
                    history = page.request.get(
                        f"{app_server.base_url}/api/chats/{chat_id}",
                    )
                    assert history.ok
                    assert (
                        answer in history.text() and example in history.text()
                    )
                    assert hidden not in history.text()
                    assert calls[-1].count("Choose dinner") == 1
                    assert calls[-1].count("Vegetarian only") == 1
                    assert calls[-1].index("Choose dinner") < calls[-1].index(
                        "Vegetarian only",
                    )
                finally:
                    browser.close()
        finally:
            release.set()
            server.shutdown()
            worker.join()
