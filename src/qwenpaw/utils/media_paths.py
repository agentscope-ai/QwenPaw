# -*- coding: utf-8 -*-
"""Pure path parsing helpers for media URL sources."""

from __future__ import annotations

import ntpath
import os
from pathlib import PurePath, PureWindowsPath
import posixpath
import re

from urllib.parse import unquote, urlparse

_REMOTE_MEDIA_SCHEMES = frozenset(
    {f"data", f"ftp", f"gs", f"http", f"https", f"oss", f"s3"},
)
# MAX_PATH - 12 is the legacy Windows directory limit in UTF-16 units.
WINDOWS_MAX_DIR_PATH = 248
_RESERVED_NAME = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$", re.I)


def windows_path_utf16_len(path: str) -> int:
    """Return *path* length in UTF-16 code units (Windows MAX_PATH unit)."""
    return len(path.encode(f"utf-16-le", errors=f"surrogatepass")) // 2


def windows_path_has_verbatim_component(path: str) -> bool:
    """Win32 may trim a name or open a DOS device instead of the file."""
    parsed = PureWindowsPath(path)
    parts = parsed.parts[1:] if parsed.anchor else parsed.parts
    return any(
        name != f".."
        and (
            name.endswith((f".", f" "))
            or _RESERVED_NAME.fullmatch(name.partition(f".")[0].rstrip())
        )
        for name in parts
    )


def windows_path_requires_verbatim(path: str) -> bool:
    """Check the full path, including the final filename."""
    if windows_path_utf16_len(path) >= WINDOWS_MAX_DIR_PATH:
        return True
    return windows_path_has_verbatim_component(path)


def strip_windows_verbatim_prefix(
    path: str,
    *,
    preserve_long_paths: bool = False,
) -> str:
    """Only drive and UNC paths have a regular Win32 equivalent."""
    if not path.startswith((f"\\\\?\\", f"//?/")):
        return path
    if path[4:8].lower() in (f"unc\\", f"unc/"):
        body = path[:2] + path[8:]
    elif re.match(r"[a-zA-Z]:[\\/]", path[4:]):
        body = path[4:]
    else:
        return path
    if preserve_long_paths and windows_path_requires_verbatim(body):
        return path
    return body


def comparison_path(path: PurePath) -> PurePath:
    """Compare resolved roots and files independently of I/O prefixes."""
    return type(path)(strip_windows_verbatim_prefix(str(path)))


def to_windows_extended_path(path: str) -> str:
    """Use extended syntax only for absolute drive and UNC paths."""
    native = path.replace(f"/", f"\\")
    if native.startswith((f"\\\\?\\", f"\\\\.\\")):
        return native
    if native.startswith(f"\\\\"):
        return f"\\\\?\\UNC\\{native[2:]}"
    if re.match(r"[a-zA-Z]:\\", native):
        return f"\\\\?\\{native}"
    return path


def windows_io_path(path: str) -> str:
    """Preserve literal Windows names and long paths for filesystem I/O."""
    if os.name == f"nt" and windows_path_requires_verbatim(path):
        return to_windows_extended_path(ntpath.normpath(path))
    return path


def encode_local_path_for_file_url(path: str) -> str:
    """Escape URI delimiters once and keep Unicode readable by DashScope."""
    path = (
        path.replace(f"%", f"%25").replace(f"#", f"%23").replace(f"?", f"%3F")
    )
    return re.sub(r" +(?=[\\/]|$)", lambda m: f"%20" * len(m[0]), path)


def path_to_file_url(path: str) -> str:
    """Encode a native path without leaking a Windows namespace into a URI."""
    if os.name == f"nt":
        path = strip_windows_verbatim_prefix(path)
        if path.startswith((f"\\\\?\\", f"//?/", f"\\\\.\\", f"//./")):
            raise ValueError(f"Unsupported Windows device path: {path}")
        if not ntpath.isabs(path) or not ntpath.splitdrive(path)[0]:
            path = os.path.abspath(path)
        path = ntpath.normpath(path).replace(f"\\", f"/")
        encoded = encode_local_path_for_file_url(path)
        return (
            f"file:{encoded}"
            if path.startswith(f"//")
            else f"file:///{encoded}"
        )
    return f"file://{encode_local_path_for_file_url(os.path.abspath(path))}"


def normalize_windows_verbatim_file_url(url: str) -> str:
    """Repair legacy URI prefixes before '?' can be parsed as a query."""
    is_uri = url[:7].lower() == f"file://"
    if is_uri:
        tail = re.sub(r"^localhost(?=/)", f"", url[7:], flags=re.I)
        tail = tail.replace(f"\\", f"/")
        match = re.match(r"/{0,2}\?/(.+)", tail)
        if not match:
            return url
        tail = match[1]
    elif os.name == f"nt" and url.startswith(f"/?/"):
        tail = url[3:]
    else:
        return strip_windows_verbatim_prefix(url)
    if tail[:4].lower() in (f"unc/", f"unc\\"):
        share = tail[4:].replace(f"\\", f"/")
        return f"file://{share}" if is_uri else f"//{share}"
    if re.match(r"[a-zA-Z]:[\\/]", tail):
        return f"file:///{tail}" if is_uri else tail
    return url


def file_url_to_path(url: str) -> str:
    """Convert a file URI to a cross-platform local path string."""
    url = normalize_windows_verbatim_file_url(url)
    if not url.startswith(f"file://"):
        return unquote(url)
    value = url[7:]
    if value[:10].lower() == f"localhost/":
        value = value[9:]
    if (
        len(value) >= 3
        and value.startswith(f"/")
        and value[1].isalpha()
        and value[2] == f":"
    ):
        value = value[1:]
    elif len(value) >= 2 and value[0].isalpha() and value[1] == f":":
        pass
    elif value.startswith(f"\\\\"):
        pass
    elif not value.startswith(f"/"):
        value = f"//{value}"
    return unquote(value)


def local_media_path(url: str) -> str | None:
    """Return a local media path, or ``None`` for a remote URL."""
    # Percent escapes have meaning only in a URI, not a native filename.
    if url.startswith(f"file://"):
        path = file_url_to_path(url)
    else:
        path = normalize_windows_verbatim_file_url(url)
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
