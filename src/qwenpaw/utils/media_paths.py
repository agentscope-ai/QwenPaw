# -*- coding: utf-8 -*-
"""Pure path parsing helpers for media URL sources."""

from __future__ import annotations

import ntpath
import os
from pathlib import Path, PurePath
import posixpath
import re

from urllib.parse import unquote, urlparse

_REMOTE_MEDIA_SCHEMES = frozenset(
    {f"data", f"ftp", f"gs", f"http", f"https", f"oss", f"s3"},
)
# Windows directory APIs fail without verbatim prefixes at MAX_PATH - 12
# UTF-16 code units.
WINDOWS_MAX_DIR_PATH = 248
_WINDOWS_RESERVED_DEVICE_NAMES = frozenset(
    {
        f"con",
        f"prn",
        f"aux",
        f"nul",
        *(f"com{idx}" for idx in range(1, 10)),
        *(f"lpt{idx}" for idx in range(1, 10)),
    },
)


def windows_path_utf16_len(path: str) -> int:
    """Return *path* length in UTF-16 code units (Windows MAX_PATH unit)."""
    return len(path.encode(f"utf-16-le", errors=f"surrogatepass")) // 2


def _is_windows_drive_path(value: str) -> bool:
    """Return True when *value* begins with a Windows drive and separator."""
    return (
        len(value) >= 3
        and value[0].isalpha()
        and value[1] == f":"
        and value[2] in (f"\\", f"/")
    )


def windows_path_has_verbatim_component(path: str) -> bool:
    """Return True when any path segment needs Windows verbatim I/O.

    Standard Win32 APIs silently strip trailing dots and spaces from path
    segments and redirect reserved DOS device names (``CON``, ``NUL``, etc.),
    so stripping ``\\\\?\\`` from such paths can open a different file.
    """
    if not path:
        return False
    body = strip_windows_verbatim_prefix(path)
    normalized = body.replace(f"\\", f"/")
    skip_prefix = 0
    if _is_windows_drive_path(normalized):
        normalized = normalized[3:]
    elif normalized.startswith(f"//"):
        normalized = normalized[2:]
        # Skip UNC server and share segments.
        skip_prefix = 2
    segments = [seg for seg in normalized.split(f"/") if seg]
    for seg in segments[skip_prefix:]:
        if seg in (f".", f".."):
            continue
        if seg.endswith((f".", f" ")):
            return True
        stem = seg.rstrip(f". ").split(f".", 1)[0].casefold()
        if stem in _WINDOWS_RESERVED_DEVICE_NAMES:
            return True
    return False


def windows_path_requires_verbatim(path: str) -> bool:
    """Return True if *path* needs ``\\\\?\\`` for length or segment safety."""
    if not path:
        return False
    if windows_path_utf16_len(path) >= WINDOWS_MAX_DIR_PATH:
        return True
    return windows_path_has_verbatim_component(path)


def strip_windows_verbatim_prefix(
    path: str,
    *,
    preserve_long_paths: bool = False,
) -> str:
    """Strip Windows verbatim drive or UNC prefixes without touching devices.

    Non-drive device paths (e.g. ``\\\\?\\Volume{...}\\...``) and POSIX paths
    are returned unchanged. When *preserve_long_paths* is True, verbatim
    prefixes are retained whenever the stripped path reaches the Windows
    legacy UTF-16 length limit or contains verbatim-only path segments (such
    as trailing dots/spaces or reserved DOS device names).
    """
    if not path:
        return path
    lowered = path[:8].casefold()
    if lowered in (f"\\\\?\\unc\\", f"//?/unc/"):
        prefix = f"\\\\" if path.startswith(f"\\\\") else f"//"
        candidate = f"{prefix}{path[8:]}"
        if preserve_long_paths and windows_path_requires_verbatim(candidate):
            return path
        return candidate
    if path.startswith((f"\\\\?\\", f"//?/")):
        rest = path[4:]
        if _is_windows_drive_path(rest):
            if preserve_long_paths and windows_path_requires_verbatim(rest):
                return path
            return rest
    return path


def comparison_path(path: Path | PurePath) -> PurePath:
    """Return a verbatim-stripped path view strictly for equality/containment.

    Preserves the concrete path class so callers can compare paths without
    losing Windows long-path I/O prefixes on the original ``Path`` object.
    """
    raw = str(path)
    stripped = strip_windows_verbatim_prefix(raw)
    if stripped != raw:
        return type(path)(stripped)
    return path


def to_windows_extended_path(path: str) -> str:
    """Add a Windows verbatim prefix so long-path I/O works with MAX_PATH."""
    if not path or path.startswith((f"\\\\?\\", f"//?/")):
        return path
    if path.startswith(f"\\\\"):
        return f"\\\\?\\UNC\\{path[2:]}"
    if path.startswith(f"//"):
        rest = path[2:].replace(f"/", f"\\")
        return f"\\\\?\\UNC\\{rest}"
    if _is_windows_drive_path(path):
        normalized = path.replace(f"/", f"\\")
        return f"\\\\?\\{normalized}"
    return path


def _escape_trailing_spaces(segment: str) -> str:
    """Percent-encode trailing spaces in a path segment."""
    stripped = segment.rstrip(f" ")
    trailing = len(segment) - len(stripped)
    if not trailing:
        return segment
    encoded_tail = f"%20" * trailing
    return f"{stripped}{encoded_tail}"


def encode_local_path_for_file_url(path: str) -> str:
    """Escape URI-structural characters in a raw filesystem path.

    Leaves non-ASCII characters readable while preventing ``%``, ``#``,
    ``?``, and segment-trailing spaces from being altered by URI parsing or
    whitespace stripping.
    """
    escaped = (
        path.replace(f"%", f"%25").replace(f"#", f"%23").replace(f"?", f"%3F")
    )
    if f" " not in escaped:
        return escaped
    parts = re.split(r"([/\\])", escaped)
    return f"".join(
        _escape_trailing_spaces(part) if part not in (f"/", f"\\") else part
        for part in parts
    )


def _recover_corrupted_verbatim_tail(
    tail: str,
    *,
    as_file_uri: bool,
) -> str | None:
    """Recover a Windows drive or UNC target following a verbatim marker."""
    if tail[:4].casefold() in (f"unc/", f"unc\\"):
        unc_body = tail[4:].replace(f"\\", f"/")
        if as_file_uri:
            return f"file://{unc_body}"
        return f"//{unc_body}"
    if _is_windows_drive_path(tail):
        if as_file_uri:
            drive_body = tail.replace(f"\\", f"/")
            return f"file:///{drive_body}"
        return tail
    return None


def normalize_windows_verbatim_file_url(url: str) -> str:
    """Normalize malformed Windows verbatim ``file://`` URIs and bare paths.

    Recovers persisted ``file:///?/C:/...``, ``file://?/C:/...``,
    ``file:////?/C:/...`` and their ``UNC`` variants across all platforms
    because an unencoded ``?`` in a ``file://`` URI is never a valid POSIX
    directory component. Bare ``/?/C:/...`` paths are normalized only on
    Windows so genuine POSIX paths remain untouched.
    """
    if not url:
        return url
    if url[:7].casefold() == f"file://":
        rest = url[7:]
        if rest[:10].casefold() == f"localhost/":
            rest = rest[9:]
        for marker in (f"/?/", f"?/", f"//?/", f"\\\\?\\"):
            if rest.startswith(marker):
                recovered = _recover_corrupted_verbatim_tail(
                    rest[len(marker) :],
                    as_file_uri=True,
                )
                if recovered is not None:
                    return recovered
        return url
    if url.startswith((f"\\\\?\\", f"//?/")):
        return strip_windows_verbatim_prefix(url)
    if os.name == f"nt" and url.startswith(f"/?/"):
        recovered = _recover_corrupted_verbatim_tail(
            url[3:],
            as_file_uri=False,
        )
        if recovered is not None:
            return recovered
    return url


def file_url_to_path(url: str) -> str:
    """Convert a file URI to a cross-platform local path string."""
    url = normalize_windows_verbatim_file_url(url)
    if not url.startswith(f"file://"):
        return unquote(url)
    value = url[7:]
    if value.startswith(f"localhost/"):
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
