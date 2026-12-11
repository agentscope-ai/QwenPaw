# -*- coding: utf-8 -*-
"""OS release labels used for diagnostics and other display surfaces."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from qwenpaw.utils.platform import display_os_release


@pytest.mark.parametrize(
    ("build", "product_type", "expected"),
    [
        (21999, 1, "10"),
        (22000, 1, "11"),
        (26320, 1, "11"),
        (26320, 3, "10"),
        (26320, 2, "10"),
    ],
)
def test_windows_release(build, product_type, expected):
    with (
        patch("qwenpaw.utils.platform.sys.platform", "win32"),
        patch("qwenpaw.utils.platform.platform.release", return_value="10"),
        patch(
            "qwenpaw.utils.platform.sys.getwindowsversion",
            return_value=SimpleNamespace(
                build=build,
                product_type=product_type,
            ),
            create=True,
        ),
    ):
        assert display_os_release() == expected


@pytest.mark.parametrize(
    "system,release",
    [("linux", "6.8.0"), ("darwin", "24.0.0")],
)
def test_non_windows_preserves_release(system, release):
    with (
        patch("qwenpaw.utils.platform.sys.platform", system),
        patch("qwenpaw.utils.platform.platform.release", return_value=release),
    ):
        assert display_os_release() == release


def test_windows_version_error_falls_back():
    with (
        patch("qwenpaw.utils.platform.sys.platform", "win32"),
        patch("qwenpaw.utils.platform.platform.release", return_value="10"),
        patch(
            "qwenpaw.utils.platform.sys.getwindowsversion",
            side_effect=OSError("unavailable"),
            create=True,
        ),
    ):
        assert display_os_release() == "10"


def test_other_windows_release_is_preserved():
    with (
        patch("qwenpaw.utils.platform.sys.platform", "win32"),
        patch("qwenpaw.utils.platform.platform.release", return_value="12"),
        patch(
            "qwenpaw.utils.platform.sys.getwindowsversion",
            return_value=SimpleNamespace(build=30000, product_type=1),
            create=True,
        ),
    ):
        assert display_os_release() == "12"


def test_display_consumers_report_windows_11():
    import json

    from qwenpaw.app.chats.utils import build_env_context
    from qwenpaw.app.community_diagnostics import environment_evidence
    from qwenpaw.backup._utils.meta import get_system_info
    from qwenpaw.utils.telemetry import get_environment_info

    with (
        patch("qwenpaw.utils.platform.sys.platform", "win32"),
        patch(
            "qwenpaw.utils.platform.platform.system",
            return_value="Windows",
        ),
        patch("qwenpaw.utils.platform.platform.release", return_value="10"),
        patch(
            "qwenpaw.utils.platform.sys.getwindowsversion",
            return_value=SimpleNamespace(build=26320, product_type=1),
            create=True,
        ),
        patch("qwenpaw.app.chats.utils.load_config") as load_config,
        patch("qwenpaw.utils.telemetry._detect_gpu", return_value=False),
    ):
        load_config.return_value.user_timezone = "UTC"
        assert "- OS: Windows 11 " in build_env_context()
        assert json.loads(environment_evidence([]))["system_release"] == "11"
        assert get_environment_info()["os_version"] == "11"
        assert get_system_info()["os_release"] == "11"
