# -*- coding: utf-8 -*-
"""Reject archive paths that alias on common destination filesystems."""

import unicodedata
from collections.abc import Iterable


def validate_portable_paths(paths: Iterable[str]) -> None:
    """Reject duplicate files and case/Unicode/trailing-dot path aliases.

    Validate independently of the exporting host's filesystem. Prefixes are
    checked too, so differently cased directory names cannot merge on restore.
    """
    names: dict[str, str] = {}
    files: set[str] = set()
    for path in paths:
        parts = path.replace("\\", "/").split("/")
        for index in range(1, len(parts) + 1):
            original = "/".join(parts[:index])
            key = "/".join(
                unicodedata.normalize("NFC", part).casefold().rstrip(" .")
                for part in parts[:index]
            )
            previous = names.setdefault(key, original)
            if previous != original or (index == len(parts) and key in files):
                raise ValueError(
                    f"Non-portable archive path collision: {path}",
                )
        files.add(key)
