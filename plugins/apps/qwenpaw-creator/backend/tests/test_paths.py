# -*- coding: utf-8 -*-
r"""Round-trip tests for ``local_path_from_file_url``.

Covers the Windows extended-length ("verbatim") prefix regression: a
``\\?\C:\...`` path fed through ``Path.as_uri()`` becomes a ``file://%3F/...``
URL whose ``%3F`` authority must be restored to the real drive/UNC path
instead of being mistaken for a remote host.
"""

import os
from pathlib import Path, PureWindowsPath

import pytest

# pylint: disable=no-name-in-module
from utils.paths import local_path_from_file_url


def test_posix_file_url_resolves_to_path():
    assert local_path_from_file_url("file:///tmp/media/a.png") == Path(
        "/tmp/media/a.png",
    )


def test_verbatim_path_encodes_to_percent_3f_authority():
    # Root cause of the reference-media failure: as_uri() turns the Windows
    # "\\?\" extended-length prefix into a "%3F" authority and percent-encodes
    # the drive colon, so a naive parser reads "%3F" as a UNC host.
    assert (
        PureWindowsPath(r"\\?\C:\Users\x\media\a.png").as_uri()
        == "file://%3F/C%3A/Users/x/media/a.png"
    )
    assert (
        PureWindowsPath(r"\\?\UNC\server\share\a.png").as_uri()
        == "file://%3F/UNC/server/share/a.png"
    )


@pytest.mark.skipif(
    os.name == "nt",
    reason="Off Windows a %3F authority is a genuine remote host",
)
def test_percent_3f_authority_rejected_off_windows():
    with pytest.raises(ValueError, match="remote authority"):
        local_path_from_file_url("file://%3F/C%3A/Users/x/a.png")


@pytest.mark.skipif(
    os.name != "nt",
    reason="Windows verbatim prefixes are Windows-specific",
)
@pytest.mark.parametrize(
    ("verbatim", "expected"),
    [
        (r"\\?\C:\Users\x\media\a.png", r"C:\Users\x\media\a.png"),
        (r"\\?\UNC\server\share\a.png", r"\\server\share\a.png"),
    ],
)
def test_verbatim_file_url_round_trips_on_windows(verbatim, expected):
    url = PureWindowsPath(verbatim).as_uri()
    assert str(local_path_from_file_url(url)) == expected
