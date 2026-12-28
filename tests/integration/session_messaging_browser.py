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


def test_new_conversation_runs_server_queue_in_order(app_server):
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
                app_server, f"http://127.0.0.1:{server.server_port}/v1",
            )
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(locale="en-US")
                    page.route(
                        "**/*",
                        lambda route: route.continue_()
                        if route.request.url.startswith(app_server.base_url + "/")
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
                            "button", name="Send", exact=True,
                        ).click()
                    assert initial.value.ok
                    assert first_entered.wait(10)
                    queue_button = page.get_by_role("button", name="Add to queue")
                    queue = page.get_by_role("list", name="Waiting messages")
                    questions = ("First follow-up", "Second follow-up")
                    for text in (*questions, "Remove this follow-up"):
                        editor.fill(text)
                        with page.expect_response("**/console/chat/input") as added:
                            queue_button.click()
                        assert added.value.json()["disposition"] == "followup_queued"
                        expect(queue.get_by_text(text, exact=True)).to_be_visible()

                    row = queue.get_by_role("listitem").filter(has_text="Remove this follow-up")
                    row.get_by_role("button", name="Delete", exact=True).click()
                    expect(row).to_have_count(0)
                    expect(queue.get_by_role("listitem")).to_have_count(2)
                    chat_id = added.value.json()["session_id"]
                    release_first.set()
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
                    page = browser.new_page(locale="en-US")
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
                        composer.fill(question)
                        with page.expect_response("**/chat/input") as added:
                            composer.press("Control+Enter")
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
                        with page.expect_response("**/api/chats/*/status"):
                            buttons.first.click()
                        assert entered.wait(5)
                        expect(buttons).to_have_count(1)
                        with page.expect_response("**/resume?*"):
                            buttons.click()
                        assert (
                            selections[0].json()["run_id"] in selections[1].url
                        )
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
