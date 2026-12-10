# -*- coding: utf-8 -*-
"""Pure path parsing helpers for media URL sources."""

from __future__ import annotations

import ntpath
import os
import posixpath
from pathlib import Path, PureWindowsPath

from urllib.parse import unquote, urlparse

from .sqlite_uri import strip_windows_extended_prefix

_REMOTE_MEDIA_SCHEMES = frozenset(
    {"data", "ftp", "gs", "http", "https", "oss", "s3"},
)


def attachment_file_uri(value: str) -> str:
    """Convert a raw absolute attachment path to a file URI on any host."""
    if value.startswith(("\\\\", "//")) or ntpath.splitdrive(value)[0]:
        path = PureWindowsPath(strip_windows_extended_prefix(value))
        if path.is_absolute():
            return path.as_uri()
    elif value.startswith(("/", "~")):
        return Path(value).expanduser().resolve().as_uri()
    return value


def file_url_to_path(url: str) -> str:
    """Convert a file URI to a cross-platform local path string."""
    if not url.startswith("file://"):
        return unquote(url)
    value = url[7:]
    if value.startswith("localhost/"):
        value = value[9:]
    if (
        len(value) >= 3
        and value.startswith("/")
        and value[1].isalpha()
        and value[2] == ":"
    ):
        value = value[1:]
    elif len(value) >= 2 and value[0].isalpha() and value[1] == ":":
        pass
    elif value.startswith("\\\\"):
        pass
    elif not value.startswith("/"):
        value = f"//{value}"
    return unquote(value)


def local_media_path(url: str) -> str | None:
    """Return a local media path, or ``None`` for a remote URL."""
    path = file_url_to_path(url)
    scheme = urlparse(path).scheme
    if scheme in _REMOTE_MEDIA_SCHEMES:
        return None
    is_windows_drive = len(path) >= 2 and path[0].isalpha() and path[1] == ":"
    if scheme and not is_windows_drive:
        return None
    return path or None


def media_basename(path: str) -> str:
    """Extract a name without treating POSIX backslashes as separators.

    Drive, UNC and explicit backslash-relative paths use Windows rules.
    Slash-rooted paths use POSIX rules. Ambiguous relative paths follow
    the host platform; cross-host callers should supply a filename hint.
    File URLs are decoded only for name extraction.
    """
    if path.startswith("file://"):
        path = file_url_to_path(path)
    windows_path = (
        (len(path) >= 2 and path[0].isalpha() and path[1] == ":")
        or path.startswith(("\\\\", "//", ".\\", "..\\"))
        or (
            os.name == "nt"
            and not path.startswith("/")
            and not urlparse(path).scheme
        )
    )
    return ntpath.basename(path) if windows_path else posixpath.basename(path)
