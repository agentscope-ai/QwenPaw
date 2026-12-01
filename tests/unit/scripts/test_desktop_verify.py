# -*- coding: utf-8 -*-
"""Unit tests for Windows desktop verification script and workflow wiring."""

from __future__ import annotations

from collections import deque
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[3]
VERIFY_SCRIPT = ROOT / "scripts" / "verify" / "desktop_verify.py"


def _load_desktop_verify():
    spec = importlib.util.spec_from_file_location(
        "desktop_verify",
        VERIFY_SCRIPT,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_stub_driver(module, page, screenshot_dir=None):
    driver = module.PlaywrightDriver.__new__(module.PlaywrightDriver)
    driver._screenshot_dir = screenshot_dir
    driver._console_events = deque(maxlen=50)
    driver._page_errors = deque(maxlen=50)
    driver._http_errors = deque(maxlen=50)
    driver._chat_api_events = deque(maxlen=50)
    driver._request_starts = {}
    driver._send_attempt = 0
    driver._page = page
    return driver


def test_attach_diagnostics_records_browser_and_http_failures() -> None:
    module = _load_desktop_verify()
    handlers: dict[str, Callable[[Any], None]] = {}

    class _FakePage:
        def on(self, event: str, handler: Callable[[Any], None]) -> None:
            handlers[event] = handler

    driver = _make_stub_driver(module, _FakePage())
    driver._attach_diagnostics()

    handlers["console"](SimpleNamespace(type="log", text="ignored"))
    handlers["console"](SimpleNamespace(type="warning", text="warn msg"))
    handlers["console"](SimpleNamespace(type="error", text="boom"))
    handlers["pageerror"](RuntimeError("uncaught"))
    chat_ok_req = SimpleNamespace(
        method="POST",
        url="http://127.0.0.1:8088/api/chats",
    )
    handlers["request"](chat_ok_req)
    handlers["response"](
        SimpleNamespace(
            status=200,
            url="http://127.0.0.1:8088/api/chats",
            request=chat_ok_req,
        ),
    )
    handlers["response"](
        SimpleNamespace(
            status=200,
            url="http://127.0.0.1:8088/api/version",
            request=SimpleNamespace(method="GET"),
        ),
    )
    handlers["response"](
        SimpleNamespace(
            status=500,
            url="http://127.0.0.1:8088/api/chats",
            request=SimpleNamespace(method="POST"),
        ),
    )
    handlers["requestfailed"](
        SimpleNamespace(
            method="POST",
            url="http://127.0.0.1:8088/api/chats",
            failure="net::ERR_CONNECTION_REFUSED",
        ),
    )

    assert list(driver._console_events) == [
        "console.warning: warn msg",
        "console.error: boom",
    ]
    assert list(driver._page_errors) == ["pageerror: uncaught"]
    assert list(driver._http_errors) == [
        "HTTP 500 POST http://127.0.0.1:8088/api/chats",
        "requestfailed POST http://127.0.0.1:8088/api/chats: "
        "net::ERR_CONNECTION_REFUSED",
    ]
    chat_events = list(driver._chat_api_events)
    assert len(chat_events) == 3
    assert chat_events[0].startswith(
        "POST http://127.0.0.1:8088/api/chats -> 200 (",
    )
    assert chat_events[1] == "POST http://127.0.0.1:8088/api/chats -> 500"
    assert chat_events[2].startswith(
        "requestfailed POST http://127.0.0.1:8088/api/chats:",
    )


def test_dump_send_diagnostics_prints_snapshot_and_saves_screenshot(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_desktop_verify()
    saved_paths: list[str] = []

    class _FakePage:
        def screenshot(self, *, path: str, full_page: bool) -> None:
            assert full_page is True
            saved_paths.append(path)

        def evaluate(self, _script: str) -> dict[str, object]:
            return {
                "url": "http://127.0.0.1:50698/chat",
                "inputTag": "TEXTAREA",
                "inputValue": "What is the tallest mountain?",
                "sendBtnExists": True,
                "sendBtnDisabled": False,
                "sendBtnClass": "qwenpaw-sender-actions-btn",
                "userBubbles": 0,
                "aiBubbles": 0,
            }

    driver = _make_stub_driver(module, _FakePage(), str(tmp_path))
    driver._http_errors.append("HTTP 500 POST http://127.0.0.1:50698/chats")
    driver._dump_send_diagnostics(2)

    captured = capsys.readouterr()
    assert len(saved_paths) == 1
    assert saved_paths[0].endswith("02-send-failed-attempt-2.png")
    assert "send-failure snapshot (attempt 2)" in captured.err
    assert "chat_api_events: none" in captured.err
    assert "HTTP 500 POST http://127.0.0.1:50698/chats" in captured.err


@pytest.mark.parametrize("observed", ["", "hello"])
def test_fill_chat_input_falls_back_to_type_when_value_mismatches(
    observed: str,
) -> None:
    module = _load_desktop_verify()
    input_box = MagicMock()
    input_box.input_value.return_value = observed

    driver = _make_stub_driver(module, MagicMock())
    driver._fill_chat_input(input_box, "hello world")

    assert input_box.click.call_count == 2
    assert input_box.focus.call_count == 2
    assert input_box.fill.call_count == 3
    input_box.fill.assert_any_call("")
    input_box.fill.assert_any_call("hello world")
    input_box.type.assert_called_once_with("hello world", delay=20)


def test_chat_one_round_dumps_diagnostics_when_user_bubble_missing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_desktop_verify()
    page = MagicMock()
    locator = MagicMock()
    locator.count.return_value = 0
    locator.first.is_visible.side_effect = [False, False, True]
    locator.first.is_enabled.return_value = True
    locator.first.input_value.return_value = "test question"
    page.locator.return_value = locator
    page.wait_for_function.side_effect = TimeoutError("timed out")
    page.evaluate.return_value = {"userBubbles": 0, "sendBtnDisabled": False}

    driver = _make_stub_driver(module, page, str(tmp_path))
    with pytest.raises(RuntimeError, match="User bubble never appeared"):
        driver.chat_one_round("test question", timeout=1)

    captured = capsys.readouterr()
    assert "send-failure snapshot (attempt 1)" in captured.err
    page.screenshot.assert_called_once()


def test_windows_verify_config_wiring() -> None:
    action_text = (
        ROOT / ".github" / "actions" / "verify-tauri-windows" / "action.yml"
    ).read_text(encoding="utf-8")
    assert 'PYTHONUNBUFFERED: "1"' in action_text
    assert "if (-not [string]::IsNullOrWhiteSpace($env:CDP_URL))" in (
        action_text
    )

    ps1_text = (
        ROOT / "scripts" / "verify" / "launch_tauri_windows.ps1"
    ).read_text(encoding="utf-8")
    assert "$env:WEBVIEW2_USER_DATA_FOLDER" in ps1_text
    assert "msedgewebview2.exe" in ps1_text
    assert r"runtime\shared\runtime.json" in ps1_text
    assert "Backend readiness probe state" in ps1_text
    assert "catch {}" not in ps1_text

    for wf_name in ("desktop-build.yml", "desktop-release.yml"):
        wf_text = (ROOT / ".github" / "workflows" / wf_name).read_text(
            encoding="utf-8",
        )
        assert "Collect desktop verify logs (Tauri Windows)" in wf_text
        assert "timeout-minutes: 20" in wf_text

    req_text = (
        ROOT / "scripts" / "verify" / "requirements-verify.txt"
    ).read_text(encoding="utf-8")
    assert "playwright>=1.40,<1.62" in req_text
