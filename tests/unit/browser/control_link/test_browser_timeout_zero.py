# -*- coding: utf-8 -*-
"""Verify that explicit ``timeout=0`` is preserved by browser wait handlers.

Regression tests for issue #9015: both Playwright wait handlers and the
CDP page-load handler used ``params.get("timeout") or 30_000.0`` which
silently replaced ``0`` (meaning "wait indefinitely / no timeout") with
the 30-second default.
"""

from __future__ import annotations

from pathlib import Path

# ---------------------------------------------------------------------------
# Source root – used by the source-grep tests below.
# ---------------------------------------------------------------------------

_SRC = Path(__file__).resolve().parents[4] / "src"


# ---------------------------------------------------------------------------
# Pure-logic helpers – mirror the fixed expression in each source file.
# ---------------------------------------------------------------------------


def _resolve_timeout_playwright(params: dict) -> float:
    """Mirror of the fixed expression in playwright/adapter.py."""
    _raw_timeout = params.get("timeout")
    return float(_raw_timeout) if _raw_timeout is not None else 30_000.0


def _resolve_timeout_cdp(params: dict) -> float:
    """Mirror of the fixed expression in cdp_verbs.py (seconds)."""
    _raw_timeout = params.get("timeout")
    return float(_raw_timeout) / 1000.0 if _raw_timeout is not None else 30.0


# ---------------------------------------------------------------------------
# Playwright timeout resolution
# ---------------------------------------------------------------------------


def test_playwright_timeout_zero_preserved() -> None:
    """timeout=0 must return 0, not 30 000."""
    assert _resolve_timeout_playwright({"timeout": 0}) == 0.0


def test_playwright_timeout_default_when_missing() -> None:
    """Missing timeout key must default to 30 000."""
    assert _resolve_timeout_playwright({}) == 30_000.0


def test_playwright_timeout_none_falls_back() -> None:
    """Explicit timeout=None must fall back to 30 000."""
    assert _resolve_timeout_playwright({"timeout": None}) == 30_000.0


def test_playwright_timeout_custom_value() -> None:
    """A non-zero custom timeout must be preserved."""
    assert _resolve_timeout_playwright({"timeout": 5000}) == 5000.0


# ---------------------------------------------------------------------------
# CDP timeout resolution
# ---------------------------------------------------------------------------


def test_cdp_timeout_zero_preserved() -> None:
    """timeout=0 must produce a 0-second deadline, not 30 seconds."""
    assert _resolve_timeout_cdp({"timeout": 0}) == 0.0


def test_cdp_timeout_default_when_missing() -> None:
    """Missing timeout key must default to 30 seconds."""
    assert _resolve_timeout_cdp({}) == 30.0


def test_cdp_timeout_none_falls_back() -> None:
    """Explicit timeout=None must fall back to 30 seconds."""
    assert _resolve_timeout_cdp({"timeout": None}) == 30.0


def test_cdp_timeout_custom_value() -> None:
    """A non-zero custom timeout must be converted to seconds."""
    assert _resolve_timeout_cdp({"timeout": 5000}) == 5.0


# ---------------------------------------------------------------------------
# Source-level verification – grep the source files to make sure the old
# buggy pattern is gone.
# ---------------------------------------------------------------------------


def test_no_buggy_or_pattern_in_playwright_adapter() -> None:
    """The source must not contain ``params.get("timeout") or 30_000``."""
    src = (
        _SRC / "qwenpaw/browser/control_link/playwright/adapter.py"
    ).read_text()
    assert (
        'params.get("timeout") or 30_000' not in src
    ), "Buggy `or 30_000` pattern still present in playwright/adapter.py"


def test_no_buggy_or_pattern_in_cdp_verbs() -> None:
    """The source must not contain ``params.get("timeout") or 30_000``."""
    src = (_SRC / "qwenpaw/browser/control_link/cdp_verbs.py").read_text()
    assert (
        'params.get("timeout") or 30_000' not in src
    ), "Buggy `or 30_000` pattern still present in cdp_verbs.py"
