# -*- coding: utf-8 -*-
"""
QwenPaw built-in tools management module P0 end-to-end test cases.

Tool module tests:
- TOOL-001: Page display + global toggle + tool card verification
- TOOL-002: Per-tool enable/disable + async-execute toggle
- TOOL-003: Global toggle state consistency

Stack: pytest + Playwright
Run with: pytest tests/test_tools.py -v
"""
from __future__ import annotations

import logging
import re
from urllib.parse import quote
import pytest
from playwright.sync_api import APIRequestContext, Page, expect

from config.settings import config
from utils.helpers import log_test_step, log_test_result

logger = logging.getLogger(__name__)


def _open_batch_menu(page: Page):
    page.get_by_role(
        "button", name=re.compile("Batch management|批量管理", re.I),
    ).click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    return menu


def _tool_states(api: APIRequestContext) -> dict[str, bool]:
    response = api.get("/api/tools")
    assert response.ok
    return {t["name"]: t["enabled"] for t in response.json()}


@pytest.mark.integration
@pytest.mark.p0
@pytest.mark.tools
class TestToolsPageDisplayAndGlobalToggle:
    """
    TOOL-001: Built-in tools page display and global toggle switching.

    Coverage:
    1. Navigate to and load /tools page
    2. Breadcrumb verification (Workspace / Built-in Tools)
    3. Global enable/disable switch display and toggling
    4. Tool card grid display
    5. Restore original state
    """

    @pytest.mark.test_id("TOOL-001")
    def test_tools_page_display_and_global_toggle(self, page: Page, request: pytest.FixtureRequest):
        """Verify built-in tools page display and global toggle."""
        test_name = request.node.name


        try:
            # 1. Visit the built-in tools page
            log_test_step("1. Visit the built-in tools page")
            page.goto(f"{config.base_url}/tools")

            # Wait for the page container to be visible
            tools_page = page.locator('div[class*="toolsPage"]')
            expect(tools_page).to_be_visible(timeout=10000)
            logger.info("Built-in tools page loaded")

            # 2. Verify breadcrumb
            log_test_step("2. Verify breadcrumb")
            breadcrumb = page.locator('[class*="breadcrumb"], [class*="Breadcrumb"]').first
            if breadcrumb.is_visible():
                breadcrumb_text = breadcrumb.inner_text().strip()
                logger.info(f"Breadcrumb text: {breadcrumb_text}")
                assert "Tools" in breadcrumb_text, (
                    "Breadcrumb should contain Tools"
                )
                logger.info("Breadcrumb verified")
            else:
                logger.warning("Breadcrumb element not found, skipping verification")

            # 3. Verify batch controls introduced by the tools redesign.
            log_test_step("3. Verify batch enable/disable controls")
            menu = _open_batch_menu(page)
            for action in ("Enable all|全部启用", "Disable all|全部禁用"):
                item = menu.get_by_role(
                    "menuitem", name=re.compile(action, re.I),
                )
                expect(item).to_contain_text(re.compile(r"\d+"))
            page.keyboard.press("Escape")
            expect(menu).to_be_hidden()

            # 4. Verify the tool card grid
            log_test_step("4. Verify the tool card grid")
            tool_cards = page.locator('div[class*="toolCard"]')
            expect(tool_cards.first).to_be_visible(timeout=15000)
            card_count = tool_cards.count()
            logger.info(f"Tool card count: {card_count}")
            assert card_count > 0, "There should be at least one tool card"

            # Verify the first tool card structure
            first_card = tool_cards.first
            expect(first_card).to_be_visible()

            # Verify the tool name
            tool_name = first_card.locator('h3[class*="toolName"]')
            expect(tool_name).to_be_visible()
            name_text = tool_name.inner_text().strip()
            logger.info(f"First tool name: {name_text}")

            tool_switch = first_card.locator('[role="switch"]').first
            expect(tool_switch).to_be_visible()
            assert tool_switch.get_attribute("aria-checked") in (
                "true",
                "false",
            )

            # Verify the description
            description = first_card.locator('p[class*="description"]')
            expect(description).to_be_visible()
            desc_text = description.inner_text().strip()
            logger.info(f"First tool description: {desc_text[:50]}...")

            log_test_result(test_name, True, 0)
            logger.info(f"Test {test_name} passed - tools page display OK")

        except Exception as e:
            logger.error(f"Test {test_name} failed: {str(e)}")
            log_test_result(test_name, False, 1)
            raise



@pytest.mark.integration
@pytest.mark.p0
@pytest.mark.tools
class TestToolEnableDisableAndAsyncToggle:
    @pytest.mark.test_id("TOOL-002")
    def test_tool_enable_disable_and_async_toggle(
        self, page: Page, api_context: APIRequestContext,
    ):
        """Verify a named switch and restore the backend value."""
        name = "read_file"
        initial = _tool_states(api_context)[name]
        page.goto(f"{config.base_url}/tools")
        switch = page.locator(
            f'[data-settings-target="tool:{name}"]',
        ).get_by_role("switch")
        expect(switch).to_have_attribute("aria-checked", str(initial).lower())
        url = f"/api/tools/{name}/toggle"
        try:
            with page.expect_response("**" + url) as response:
                switch.click()
            assert response.value.ok
            expect(switch).to_have_attribute(
                "aria-checked", str(not initial).lower(),
            )
            assert _tool_states(api_context)[name] != initial
        finally:
            if _tool_states(api_context)[name] != initial:
                assert api_context.patch(url).ok
            assert _tool_states(api_context)[name] == initial


# ============================================================================

@pytest.mark.integration
@pytest.mark.p2
@pytest.mark.tools
class TestToolsGlobalToggleConsistency:
    """TOOL-003: Batch enable and disable state consistency."""

    @pytest.mark.test_id("TOOL-003")
    def test_global_toggle_consistency(
        self,
        page: Page,
        api_context: APIRequestContext,
        request: pytest.FixtureRequest,
    ):
        """Verify batch controls update every tool and restore prior states."""
        test_name = request.node.name
        original = _tool_states(api_context)
        assert original
        writes = []
        page.on(
            "request",
            lambda req: writes.append(req.url)
            if req.method == "PATCH" and req.url.endswith("/toggle")
            else None,
        )

        def flip(name: str) -> None:
            url = "/api/tools/" + quote(name, safe="") + "/toggle"
            assert api_context.patch(url).ok

        try:
            if not any(original.values()):
                flip(next(iter(original)))
            initial = _tool_states(api_context)
            page.goto(f"{config.base_url}/tools")
            trigger = page.locator('button[aria-haspopup="menu"]').filter(
                has_text=re.compile("Batch management|批量管理", re.I),
            )
            for action, target, cancel in [
                ("Disable all|全部禁用", False, True),
                ("Disable all|全部禁用", False, False),
                ("Enable all|全部启用", True, False),
            ]:
                count = sum(v != target for v in initial.values())
                menu = _open_batch_menu(page)
                item = menu.get_by_role(
                    "menuitem", name=re.compile(action, re.I),
                )
                expect(item).to_contain_text(str(count))
                item.click()
                dialog = page.get_by_role("dialog")
                expect(dialog).to_be_visible()
                if cancel:
                    dialog.get_by_role(
                        "button", name=re.compile(r"Cancel|取\s*消"),
                    ).click()
                    expect(dialog).to_be_hidden()
                    assert not writes
                    assert _tool_states(api_context) == initial
                    continue
                confirm = dialog.get_by_role(
                    "button", name=re.compile("Enable|启用" if target
                                              else "Disable|禁用"),
                )
                expect(confirm).to_contain_text(str(count))
                writes.clear()
                confirm.click()
                expect(dialog).to_be_hidden()
                expect(trigger).not_to_have_attribute(
                    "aria-disabled", "true", timeout=30000,
                )
                assert len(set(writes)) == len(writes) == count
                initial = dict.fromkeys(original, target)
                assert _tool_states(api_context) == initial
                switches = page.get_by_role("switch")
                expect(switches).to_have_count(len(initial))
                expect(page.locator(
                    f'[role="switch"][aria-checked="{str(target).lower()}"]',
                )).to_have_count(len(initial))
            log_test_result(test_name, True, 0)
        finally:
            for name, enabled in _tool_states(api_context).items():
                if name in original and enabled != original[name]:
                    flip(name)
            assert _tool_states(api_context) == original


# ============================================================================
# TOOL-P2-001: Async-execute toggle verification
# ============================================================================

@pytest.mark.integration
@pytest.mark.p2
@pytest.mark.tools
class TestToolAsyncSwitch:
    """TOOL-P2-001: Async-execute toggle verification."""

    @pytest.mark.test_id("TOOL-P2-001")
    def test_tool_async_switch(
        self, page: Page, api_context: APIRequestContext,
    ):
        """Test the async action separately from the enable switch."""
        name = "execute_shell_command"
        url = f"/api/tools/{name}"

        def read():
            response = api_context.get("/api/tools")
            assert response.ok
            return next(t for t in response.json() if t["name"] == name)

        initial = read()
        original = initial["async_execution"]
        try:
            if not initial["enabled"]:
                assert api_context.patch(url + "/toggle").ok
            page.goto(f"{config.base_url}/tools")
            button = page.locator(
                f'[data-settings-target="tool:{name}"] '
                '[data-settings-target="tools.asyncExecution"]',
            )
            for target in (not original, original):
                with page.expect_response(
                    "**" + url + "/async-execution",
                ) as response:
                    button.click()
                assert response.value.ok
                expect(button).to_have_attribute(
                    "aria-pressed", str(target).lower(),
                )
                assert read()["async_execution"] == target
        finally:
            current = read()
            if current["async_execution"] != original:
                assert api_context.patch(
                    url + "/async-execution",
                    data={"async_execution": original},
                ).ok
            if current["enabled"] != initial["enabled"]:
                assert api_context.patch(url + "/toggle").ok
            assert read() == initial
