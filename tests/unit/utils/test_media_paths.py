# -*- coding: utf-8 -*-
"""File name extraction preserves POSIX names and explicit Windows paths."""

from types import SimpleNamespace

import pytest

from qwenpaw.utils import media_paths


@pytest.mark.parametrize("host", ["posix", "nt"])
@pytest.mark.parametrize(
    "path, expected",
    [
        (r"/tmp/invoice\real.png", r"invoice\real.png"),
        (r"C:\files\real.png", "real.png"),
        (r"\\server\share\real.png", "real.png"),
        (r".\dir\real.png", "real.png"),
        (r"..\dir\real.png", "real.png"),
        (r"file://C:\files\real.png", "real.png"),
        (r"file://\\server\share\real.png", "real.png"),
        ("file:///C:/files/real.png", "real.png"),
        ("file://server/share/real.png", "real.png"),
        ("file:///tmp/invoice%5Creal.png", r"invoice\real.png"),
    ],
)
def test_explicit_path_flavors_are_host_independent(
    monkeypatch,
    host,
    path,
    expected,
):
    monkeypatch.setattr(media_paths, "os", SimpleNamespace(name=host))
    assert media_paths.media_basename(path) == expected


@pytest.mark.parametrize(
    "host, expected",
    [("posix", r"invoice\real.png"), ("nt", "real.png")],
)
def test_ambiguous_relative_path_follows_host(monkeypatch, host, expected):
    monkeypatch.setattr(media_paths, "os", SimpleNamespace(name=host))
    assert media_paths.media_basename(r"invoice\real.png") == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        (r"\\?\C:\Users\Admin\file.txt", r"C:\Users\Admin\file.txt"),
        (r"\\?\c:/Users/Admin/file.txt", "c:/Users/Admin/file.txt"),
        ("//?/C:/Users/Admin/file.txt", "C:/Users/Admin/file.txt"),
        (r"\\?\UNC\server\share\file.txt", r"\\server\share\file.txt"),
        ("//?/UNC/server/share/file.txt", "//server/share/file.txt"),
        (r"\\?\Volume{1234}\file.txt", r"\\?\Volume{1234}\file.txt"),
        ("/tmp/file.txt", "/tmp/file.txt"),
    ],
)
def test_strip_windows_verbatim_prefix_cases(raw, expected):
    assert media_paths.strip_windows_verbatim_prefix(raw) == expected


def test_strip_windows_verbatim_prefix_preserves_long_paths():
    short = r"\\?\C:\Users\Admin\ws"
    long_body = f"C:\\" + f"a" * 260 + f"\\ws"
    long_verbatim = f"\\\\?\\{long_body}"
    assert (
        media_paths.strip_windows_verbatim_prefix(
            short,
            preserve_long_paths=True,
        )
        == r"C:\Users\Admin\ws"
    )
    assert (
        media_paths.strip_windows_verbatim_prefix(
            long_verbatim,
            preserve_long_paths=True,
        )
        == long_verbatim
    )


def test_strip_windows_verbatim_prefix_uses_utf16_code_units_for_non_bmp():
    # Each U+20000 character is 1 Python code point but 2 UTF-16 code units.
    non_bmp = f"\U00020000" * 125
    body = f"C:\\{non_bmp}"
    assert len(body) < 248
    assert media_paths.windows_path_utf16_len(body) >= 248
    verbatim = f"\\\\?\\{body}"
    assert (
        media_paths.strip_windows_verbatim_prefix(
            verbatim,
            preserve_long_paths=True,
        )
        == verbatim
    )


@pytest.mark.parametrize("host", ["posix", "nt"])
@pytest.mark.parametrize(
    "url, expected",
    [
        (
            "file:///?/C:/Users/Admin/media/outbound/id/data/"
            "logagent-rust-cpui-%E8%A7%84%E5%88%92.txt",
            "C:/Users/Admin/media/outbound/id/data/"
            "logagent-rust-cpui-规划.txt",
        ),
        ("file://?/C:/demo/report.txt", "C:/demo/report.txt"),
        ("file:////?/C:/demo/report.txt", "C:/demo/report.txt"),
        (
            "file:///?/UNC/server/share/report.txt",
            "//server/share/report.txt",
        ),
        ("file:///C:/demo/report%2520.txt", "C:/demo/report%20.txt"),
        ("file:///C:/demo/report%231.txt", "C:/demo/report#1.txt"),
    ],
)
def test_corrupted_verbatim_file_urls_recover_cross_platform(
    monkeypatch,
    host,
    url,
    expected,
):
    monkeypatch.setattr(media_paths, "os", SimpleNamespace(name=host))
    assert media_paths.file_url_to_path(url) == expected
    assert media_paths.local_media_path(url) == expected


def test_bare_question_path_untouched_on_posix_and_recovered_on_nt(
    monkeypatch,
):
    bare = f"/?/C:/demo/report.txt"
    monkeypatch.setattr(media_paths, "os", SimpleNamespace(name=f"posix"))
    assert media_paths.normalize_windows_verbatim_file_url(bare) == bare
    assert media_paths.file_url_to_path(bare) == bare

    monkeypatch.setattr(media_paths, "os", SimpleNamespace(name=f"nt"))
    assert (
        media_paths.normalize_windows_verbatim_file_url(bare)
        == f"C:/demo/report.txt"
    )
    assert media_paths.file_url_to_path(bare) == f"C:/demo/report.txt"


def test_remote_url_with_verbatim_like_query_not_rewritten():
    remote = f"https://example.com/?/C:/demo/report.txt"
    assert media_paths.normalize_windows_verbatim_file_url(remote) == remote
    assert media_paths.local_media_path(remote) is None


@pytest.mark.parametrize(
    "raw, expected_verbatim",
    [
        (r"\\?\C:\ws\notes.", True),
        (r"\\?\C:\ws\notes ", True),
        (r"\\?\C:\ws\dir.\report.txt", True),
        (r"\\?\C:\ws\CON", True),
        (r"\\?\C:\ws\nul.txt", True),
        (r"\\?\C:\ws\notes", False),
        (r"\\?\C:\ws\report .txt", False),
    ],
)
def test_windows_verbatim_component_detection_and_strip_preserve(
    raw,
    expected_verbatim,
):
    assert media_paths.windows_path_has_verbatim_component(raw) is (
        expected_verbatim
    )
    preserved = media_paths.strip_windows_verbatim_prefix(
        raw,
        preserve_long_paths=True,
    )
    if expected_verbatim:
        assert preserved == raw
    else:
        assert not preserved.startswith(f"\\\\?\\")


def test_encode_local_path_escapes_trailing_space_only():
    assert (
        media_paths.encode_local_path_for_file_url(f"C:/ws/notes ")
        == f"C:/ws/notes%20"
    )
    assert (
        media_paths.encode_local_path_for_file_url(f"C:/ws/dir /notes ")
        == f"C:/ws/dir%20/notes%20"
    )
    assert (
        media_paths.encode_local_path_for_file_url(f"C:/ws/report .txt")
        == f"C:/ws/report .txt"
    )
