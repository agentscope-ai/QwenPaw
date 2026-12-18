# -*- coding: utf-8 -*-
"""Opt-in Chromium acceptance. Build Console and install Playwright Chromium.

QWENPAW_CONSOLE_STATIC_DIR="$PWD/console/dist" python -m pytest \
    tests/integration/session_messaging_browser.py
"""

import json
import threading
from http.server import ThreadingHTTPServer

from playwright.sync_api import expect, sync_playwright

from helpers import MockLLMHandler, register_mock_provider


def test_two_send_now_clicks_reach_the_successor_in_order(app_server):
    entered = threading.Event()
    release = threading.Event()
    calls = []

    class Model(MockLLMHandler):
        def _read_body(self):
            body = super()._read_body()
            if body.get("stream"):
                calls.append(json.dumps(body["messages"], ensure_ascii=False))
                entered.set()
                assert release.wait(30)
            return body

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        server.response_text = "Dinner recommendation"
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
                    for question in ("Choose dinner", "Vegetarian only"):
                        composer.fill(question)
                        with page.expect_response("**/chat/input") as added:
                            composer.press("Control+Enter")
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
                    with page.expect_response(lambda r: len(selections) == 2):
                        buttons.evaluate_all(
                            "rows => rows.forEach(row => row.click())",
                        )
                    assert all(r.ok and run_id in r.url for r in selections)
                    release.set()
                    expect(
                        page.get_by_text(server.response_text).last,
                    ).to_be_visible(timeout=15000)
                    page.reload()
                    expect(
                        page.get_by_text(server.response_text).last,
                    ).to_be_visible()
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
