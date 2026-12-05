# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Keep explicit zero browser wait timeouts consistent across backends."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import qwenpaw.browser.control_link.cdp_verbs as cdp_verbs
from qwenpaw.browser.control_link.cdp_verbs import CdpVerbsMixin
from qwenpaw.browser.control_link.playwright.adapter import (
    PlaywrightControlLink,
)


def _owner_params(**extra):
    params = {
        "workspace_id": "ws",
        "session_id": "s1",
        "context": "incognito",
    }
    params.update(extra)
    return params


@pytest.mark.asyncio
async def test_playwright_locator_wait_preserves_zero_timeout(monkeypatch):
    """Playwright must receive zero instead of the 30-second default."""
    locator = AsyncMock()
    link = PlaywrightControlLink()
    monkeypatch.setattr(link, "_page", lambda *_args: object())
    monkeypatch.setattr(link, "_touch", lambda *_args: None)
    monkeypatch.setattr(
        "qwenpaw.browser.control_link.playwright.adapter._locator_from_spec",
        lambda *_args: locator,
    )

    await link._m_locator_wait_for(
        _owner_params(spec=[], timeout=0),
    )

    locator.wait_for.assert_awaited_once_with(state="visible", timeout=0.0)


@pytest.mark.asyncio
async def test_playwright_load_wait_preserves_zero_timeout(monkeypatch):
    """Page lifecycle waits must preserve the same zero-timeout contract."""
    page = AsyncMock()
    page.url = "https://example.test"
    link = PlaywrightControlLink()
    monkeypatch.setattr(link, "_page", lambda *_args: page)
    monkeypatch.setattr(link, "_touch", lambda *_args: None)

    result = await link._m_wait_for_load_state(
        _owner_params(state="load", timeout=0),
    )

    page.wait_for_load_state.assert_awaited_once_with(
        "load",
        timeout=0.0,
    )
    assert result == {"state": "load", "url": "https://example.test"}


class _FakeCdpLink(CdpVerbsMixin):
    def __init__(self) -> None:
        self.ready_states = iter(("loading", "complete"))

    async def _cdp(self, *_args, **_kwargs):
        return {"result": {"value": next(self.ready_states)}}


@pytest.mark.asyncio
async def test_cdp_load_wait_zero_has_no_local_deadline(monkeypatch):
    """A zero timeout must not be converted into the 30-second default."""
    link = _FakeCdpLink()
    times = iter((0.0, 31.0))
    monkeypatch.setattr(
        cdp_verbs,
        "time",
        SimpleNamespace(monotonic=lambda: next(times)),
    )
    monkeypatch.setattr(cdp_verbs.asyncio, "sleep", AsyncMock())

    result = await link._m_wait_for_load_state(
        _owner_params(state="load", timeout=0),
    )

    assert result == {"state": "load", "ready_state": "complete"}
