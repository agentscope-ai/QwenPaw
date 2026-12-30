# -*- coding: utf-8 -*-
"""Write a small diagnostic record for a failed query to a JSON file.

The record holds the exception, its traceback, the request identifiers, the
model name and the request parameters without the message content. It leaves
out the agent state: the runtime saves the session before the error hooks
run, and ``/dump_history`` exports the conversation on demand. Copying that
state into every record is what made each dump several megabytes.

Records are bounded by file count and total size, so a persistent model
outage cannot fill the directory.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import tempfile
import threading
import traceback
from datetime import datetime, timezone
from typing import Any

from ..channels.schema import DEFAULT_CHANNEL

logger = logging.getLogger(__name__)

DUMP_PREFIX = "qwenpaw_query_error_"
DUMP_SUFFIX = ".json"

_MAX_FILES = 1000
_MAX_TOTAL_BYTES = 50 * 1024**2

_FIELD_BYTES = 256
_MESSAGE_BYTES = 2 * 1024
_TRACE_TAIL_BYTES = 24 * 1024
_REQUEST_MAX_BYTES = 16 * 1024
_REQUEST_EXCLUDED_FIELDS = frozenset({"input"})
_TEMP_SUFFIX = ".json.tmp"

_DIR_ENV = "QWENPAW_QUERY_ERROR_DUMP_DIR"

_prune_lock = threading.Lock()


def _dump_directory() -> str:
    """Return the configured dump directory, creating it when needed."""
    configured = os.getenv(_DIR_ENV, "").strip()
    if not configured:
        return tempfile.gettempdir()
    directory = os.path.abspath(os.path.expanduser(configured))
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "Cannot create %s=%r (%s); falling back to %s",
            _DIR_ENV,
            configured,
            exc,
            tempfile.gettempdir(),
        )
        return tempfile.gettempdir()
    return directory


def _safe_json_serialize(obj: object) -> object:
    """Convert object to JSON-serializable form; use str() for unknowns."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, (list, tuple)):
        return [_safe_json_serialize(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _safe_json_serialize(v) for k, v in obj.items()}
    return str(obj)


def _clip(value: Any, limit: int, *, tail: bool = False) -> tuple[Any, bool]:
    """Return ``value`` as text of at most ``limit`` UTF-8 bytes.

    ``None`` stays ``None``. The second item tells whether text was cut.
    A character split by the cut is dropped.
    """
    if value is None:
        return None, False
    text = value if isinstance(value, str) else str(value)
    data = text.encode("utf-8", errors="replace")
    if len(data) <= limit:
        return text, False
    data = data[-limit:] if tail else data[:limit]
    return data.decode("utf-8", errors="ignore"), True


def _request_to_dict(request: Any) -> Any:
    """Serialize the request parameters without the message content.

    ``input`` carries the user's messages and attachments (possibly inline
    base64 media); the session already holds them, so they are left out.
    """
    if request is None:
        return None
    try:
        raw: Any
        if hasattr(request, "model_dump"):
            raw = request.model_dump(exclude=set(_REQUEST_EXCLUDED_FIELDS))
        else:
            raw = dict(vars(request))
        if not isinstance(raw, dict):
            raw = dict(vars(request))
        for key in _REQUEST_EXCLUDED_FIELDS:
            raw.pop(key, None)
        return _safe_json_serialize(raw)
    except Exception as err:
        return {"_serialize_error": type(err).__name__}


def _bounded_request(request: Any) -> tuple[Any, bool]:
    """Return the request parameters, omitted when they exceed the cap."""
    params = _request_to_dict(request)
    if params is None:
        return None, False
    size = len(json.dumps(params, ensure_ascii=False).encode("utf-8"))
    if size <= _REQUEST_MAX_BYTES:
        return params, False
    return {
        "_omitted": "request parameters exceeded the size limit",
        "_bytes": size,
    }, True


def _collect_dumps(directory: str) -> list[tuple[str, float, int]] | None:
    """List regular dump files as (path, mtime, size), or None on failure."""
    entries: list[tuple[str, float, int]] = []
    try:
        with os.scandir(directory) as scan:
            for entry in scan:
                if not entry.name.startswith(DUMP_PREFIX):
                    continue
                if not entry.name.endswith(DUMP_SUFFIX):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                entries.append((entry.path, info.st_mtime, info.st_size))
    except OSError as exc:
        logger.warning(
            "Cannot scan query error dump dir %s: %s",
            directory,
            exc,
        )
        return None
    return entries


def _prune_dumps(
    directory: str,
    keep_path: str | None = None,
) -> None:
    """Delete old dumps so the directory stays within its retention limits.

    The new dump (``keep_path``) is counted first and always retained, so a
    clock step or an mtime tie cannot push the directory over its limits.
    Dumps are written atomically, so every matching file is complete.
    """
    with _prune_lock:
        entries = _collect_dumps(directory)
        if entries is None:
            return

        entries.sort(
            key=lambda item: (item[0] == keep_path, item[1]),
            reverse=True,
        )
        kept = 0
        total = 0
        pruned = 0
        for path, _mtime, size in entries:
            if path != keep_path and (
                kept >= _MAX_FILES or total + size > _MAX_TOTAL_BYTES
            ):
                try:
                    os.unlink(path)
                    pruned += 1
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logger.warning(
                        "Cannot remove query error dump %s: %s",
                        path,
                        exc,
                    )
                continue
            kept += 1
            total += size

        if pruned > 1:
            logger.info(
                "Pruned %s query error dump(s) from %s",
                pruned,
                directory,
            )
        elif pruned:
            logger.debug("Pruned an old query error dump from %s", directory)


def _build_payload(
    request: Any,
    exc: BaseException,
    model_name: Any,
) -> dict[str, Any]:
    """Assemble the diagnostic record with every field bounded."""
    truncated = False

    def clip(value: Any, limit: int, *, tail: bool = False) -> Any:
        nonlocal truncated
        text, cut = _clip(value, limit, tail=tail)
        truncated = truncated or cut
        return text

    request_info: dict[str, Any] = {}
    if request is not None:
        request_info = {
            "session_id": clip(
                getattr(request, "session_id", None),
                _FIELD_BYTES,
            ),
            "user_id": clip(getattr(request, "user_id", None), _FIELD_BYTES),
            "channel": clip(
                getattr(request, "channel", DEFAULT_CHANNEL),
                _FIELD_BYTES,
            ),
        }
    params, params_omitted = _bounded_request(request)
    trace = "".join(
        traceback.format_exception(type(exc), exc, exc.__traceback__),
    )

    payload: dict[str, Any] = {
        "trace": clip(trace, _TRACE_TAIL_BYTES, tail=True),
        "exception_type": clip(type(exc).__name__, _FIELD_BYTES),
        "exception_message": clip(str(exc), _MESSAGE_BYTES),
        "model_name": clip(model_name, _FIELD_BYTES),
        "request_info": request_info,
        "request": params,
        "ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if truncated or params_omitted:
        payload["truncated"] = True
    return payload


def _write_payload(directory: str, payload: dict[str, Any]) -> str:
    """Write the payload atomically, removing it if the write fails."""
    fd, temp_path = tempfile.mkstemp(
        prefix=DUMP_PREFIX,
        suffix=_TEMP_SUFFIX,
        dir=directory,
        text=True,
    )
    final_path = temp_path[: -len(_TEMP_SUFFIX)] + DUMP_SUFFIX
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(temp_path, final_path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return final_path


def _prune_guarded(
    directory: str,
    keep_path: str,
) -> None:
    """Prune dumps without letting cleanup failures lose the new dump."""
    try:
        _prune_dumps(directory, keep_path=keep_path)
    except Exception:
        logger.warning(
            "Failed to prune query error dumps in %s",
            directory,
            exc_info=True,
        )


def write_query_error_dump(
    request: Any,
    exc: BaseException,
    model_name: Any = None,
) -> str | None:
    """Write a diagnostic record for one failed query to a JSON file.

    Every call writes its own file, so each failure (and each user sharing a
    session) gets a path describing that failure only.

    Returns the path of the new record, or None if the write failed.
    """
    try:
        directory = _dump_directory()
        payload = _build_payload(request, exc, model_name)
        path = _write_payload(directory, payload)
        _prune_guarded(directory, path)
        return path
    except Exception as dump_err:
        logger.warning("Failed to write query error dump: %s", dump_err)
        return None
