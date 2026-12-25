# -*- coding: utf-8 -*-
"""Unit tests for community diagnostics environment evidence."""

from __future__ import annotations

import json
import platform
import sys
from types import SimpleNamespace

import pytest

from qwenpaw.app.community_diagnostics import environment_evidence


def test_environment_evidence_windows_11_python_311_style(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reports Windows 11 and system_build when Python 3.11 returns '10'."""
    fake_ver = SimpleNamespace(major=10, minor=0, build=26320, product_type=1)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        sys,
        "getwindowsversion",
        lambda: fake_ver,
        raising=False,
    )
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "release", lambda: "10")
    monkeypatch.setattr(platform, "machine", lambda: "AMD64")

    data = json.loads(environment_evidence([]))
    assert data["system"] == "Windows"
    assert data["system_release"] == "11"
    assert data["system_build"] == "26320"


@pytest.mark.parametrize(
    ("sys_plat", "os_name", "raw_release"),
    [
        ("linux", "Linux", "6.8.0-45-generic"),
        ("darwin", "Darwin", "24.1.0"),
    ],
)
def test_environment_evidence_non_windows_omits_system_build(
    monkeypatch: pytest.MonkeyPatch,
    sys_plat: str,
    os_name: str,
    raw_release: str,
) -> None:
    """Linux and macOS do not add a system_build field."""
    monkeypatch.setattr(sys, "platform", sys_plat)
    monkeypatch.setattr(platform, "system", lambda: os_name)
    monkeypatch.setattr(platform, "release", lambda: raw_release)
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")

    data = json.loads(environment_evidence([]))
    assert data["system"] == os_name
    assert data["system_release"] == raw_release
    assert "system_build" not in data
