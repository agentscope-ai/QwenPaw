# -*- coding: utf-8 -*-
"""Legacy session deserialization for agentscope 1.x payloads.

The single load-bearing export is :func:`msg_from_dict`, used via the
``Msg.from_dict`` polyfill installed in ``_compat/__init__.py``.  It
rehydrates session JSON written by 1.x — translating the old field
shape (``timestamp`` → ``created_at``) and the old per-modality block
types (``image`` / ``audio`` / ``video`` → ``DataBlock``;
``tool_use`` → ``ToolCallBlock``) on the fly.  See the in-tree caller
``agents/command_handler.py:_load_history``.

Once all on-disk sessions have been re-saved in the 2.0 format this
whole module can be deleted together with the polyfill.
"""

from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import unquote

from agentscope.message import (
    Base64Source,
    DataBlock,
    ToolCallBlock,
    URLSource,
)

from ..utils.media_paths import (
    encode_local_path_for_file_url,
    media_basename,
    normalize_windows_verbatim_file_url,
    strip_windows_verbatim_prefix,
)

_MODALITY_DEFAULT_MIME = {
    "image": "image/*",
    "audio": "audio/*",
    "video": "video/*",
}


def _ensure_url_scheme(url: str) -> str:
    """Prepend ``file://`` when *url* is an absolute local path.

    Handles Unix paths (``/``, ``~``), Windows drive paths
    (e.g. ``C:\\`` or ``C:/``), Windows verbatim paths (``\\\\?\\``),
    and Windows UNC paths (``\\\\server\\share\\x.png``).

    When the literal local path already exists on disk, preserves literal
    ``%`` sequences (such as ``report%20.png``) by escaping them rather than
    calling ``unquote()`` first. Otherwise falls back to ``unquote()`` for
    legacy percent-encoded non-ASCII paths while escaping URI-structural
    characters (``%``, ``#``, ``?``) so they cannot corrupt URL parsing.
    """
    if url[:7].casefold() == f"file://":
        return normalize_windows_verbatim_file_url(url)

    cleaned = strip_windows_verbatim_prefix(url)
    if cleaned.startswith((f"/", f"~")):
        literal = Path(cleaned).expanduser()
        if literal.exists():
            resolved = str(literal.resolve())
        else:
            resolved = str(Path(unquote(cleaned)).expanduser().resolve())
    elif (
        len(cleaned) >= 3
        and cleaned[0].isalpha()
        and cleaned[1] == f":"
        and cleaned[2] in (f"/", f"\\")
    ):
        raw_path = Path(url)
        literal = Path(cleaned)
        if raw_path.exists():
            resolved = str(raw_path.resolve())
        elif literal.exists():
            resolved = str(literal.resolve())
        else:
            resolved = str(Path(unquote(cleaned)).resolve())
    elif cleaned.startswith(f"\\\\"):
        if os.path.exists(url) or os.path.exists(cleaned):
            resolved = cleaned
        else:
            resolved = unquote(cleaned)
    else:
        return url

    resolved = strip_windows_verbatim_prefix(resolved).replace(f"\\", f"/")
    encoded = encode_local_path_for_file_url(resolved)
    if encoded.startswith(f"//"):
        # UNC path: \\server\share\... -> file://server/share/...
        unc_body = encoded.lstrip(f"/")
        return f"file://{unc_body}"
    if not encoded.startswith(f"/"):
        encoded = f"/{encoded}"
    return f"file://{encoded}"


def _coerce_source(
    source: Any,
    modality: str,
) -> Base64Source | URLSource:
    """Normalize the legacy ``source`` dict to a 2.0 source model.

    The old blocks accepted dicts like ``{"type": "url", "url": ...}`` or
    ``{"type": "base64", "data": ..., "media_type": ...}``.  In 2.0
    ``media_type`` is required, so we infer it from the URL extension /
    modality when the caller omitted it.
    """
    if isinstance(source, (Base64Source, URLSource)):
        return source
    if not isinstance(source, Mapping):
        raise TypeError(
            f"Unsupported source for media block: {type(source)!r}",
        )

    src_type = source.get("type")
    if src_type == "url":
        # Legacy sessions (pre-2.0) sometimes stored local filesystem
        # paths in ``url`` (e.g. WeCom images under the working dir).
        # ``URLSource`` requires an absolute RFC 3986 URI, so normalize
        # local paths to ``file://`` URIs here; the provider layer
        # resolves those back to on-disk files when building requests.
        url = _ensure_url_scheme(str(source["url"]))
        media_type = source.get("media_type")
        if not media_type:
            guessed, _ = mimetypes.guess_type(str(url))
            media_type = guessed or _MODALITY_DEFAULT_MIME.get(
                modality,
                "application/octet-stream",
            )
        return URLSource(type="url", url=url, media_type=media_type)
    if src_type == "base64":
        media_type = source.get("media_type") or _MODALITY_DEFAULT_MIME.get(
            modality,
            "application/octet-stream",
        )
        return Base64Source(
            type="base64",
            data=source["data"],
            media_type=media_type,
        )
    raise ValueError(f"Unknown source type: {src_type!r}")


# ---------------------------------------------------------------------------
# Msg deserialization shim.
# Sessions saved by 1.x stored messages as ``{id, name, role, content,
# metadata, timestamp}``; 2.0 uses ``{name, content, role, id, metadata,
# created_at, finished_at, usage}``.  ``Msg.from_dict`` is gone in 2.0,
# so we provide a translator that accepts either shape.
# ---------------------------------------------------------------------------


# pylint: disable=too-many-return-statements, too-many-branches
def _coerce_block(block: Any) -> Any:
    """Map a stored content block dict to a 2.0 block instance.

    Old per-modality blocks (``image`` / ``audio`` / ``video``) are
    rewritten to the unified ``DataBlock``; legacy ``tool_use`` blocks
    are rewritten to ``ToolCallBlock`` (with ``input`` JSON-encoded if
    needed); legacy ``file`` blocks are downgraded to text placeholders.
    Anything else is returned as-is so the union discriminator on
    ``Msg.content`` can handle it.
    """
    if not isinstance(block, Mapping):
        return block
    btype = block.get("type")
    if btype in ("image", "audio", "video"):
        source = block.get("source")
        if source is None:
            return block
        return DataBlock(
            source=_coerce_source(source, btype),
            name=block.get("name"),
        )
    if btype == "tool_use":
        raw = block.get("input") or block.get("raw_input") or "{}"
        if isinstance(raw, str):
            input_str = raw
        else:
            input_str = json.dumps(raw, ensure_ascii=False)
        return ToolCallBlock(
            id=block.get("id", ""),
            name=block.get("name", ""),
            input=input_str,
        )
    if btype == "tool_result":
        output = block.get("output")
        # TODO: handle ``state`` field on tool_result blocks.
        if isinstance(output, list):
            new_block = dict(block)
            new_block["output"] = [_coerce_block(b) for b in output]
            return new_block
        return block
    if btype == "file":
        filename = block.get("filename") or block.get("name") or ""
        source = block.get("source")
        if isinstance(source, Mapping):
            source_type = source.get("type")
            if source_type == "url":
                path = source.get("url") or ""
            elif source_type == "base64":
                path = ""
            else:
                path = ""
        else:
            path = str(source) if source else ""
        filename = filename or (media_basename(path) if path else "") or "file"
        text = (
            f"File '{filename}' is available at: {path}"
            if path
            else f"File '{filename}'"
        )
        return {"type": "text", "text": text}
    return block


def msg_from_dict(data: Mapping[str, Any]) -> Any:
    """Build an :class:`agentscope.message.Msg` from a saved dict.

    Handles both 1.x (``timestamp``) and 2.0 (``created_at``) shapes.
    Skips fields that are not recognised so partially-corrupt fixtures
    don't break loading.
    """
    from agentscope.message import Msg  # local import to ease shim usage

    payload: dict[str, Any] = dict(data)

    # Field rename: 1.x ``timestamp`` -> 2.0 ``created_at``.
    if "created_at" not in payload and "timestamp" in payload:
        payload["created_at"] = payload.pop("timestamp")
    else:
        payload.pop("timestamp", None)

    # Translate legacy content blocks in place.
    content = payload.get("content")
    if isinstance(content, str):
        # 1.x stored plain-text content as a bare string; 2.0 requires a list
        # of typed blocks.  Wrap it in a single text block.
        payload["content"] = [{"type": "text", "text": content}]
        content = payload["content"]
    if isinstance(content, list):
        payload["content"] = [_coerce_block(b) for b in content]
        content = payload["content"]

    # 2.0 restricts ``system`` messages to text-only blocks and ``user``
    # messages to text/data blocks.  1.x qwenpaw routinely stored
    # ``tool_result`` blocks under ``role="system"`` (and similar tool
    # plumbing under ``role="user"``); promote those to ``assistant`` so
    # the model validator accepts them.
    role = payload.get("role")
    if isinstance(content, list) and role in ("system", "user"):
        allowed_types = {"text"} if role == "system" else {"text", "data"}
        for block in content:
            btype = getattr(block, "type", None)
            if btype is None and isinstance(block, Mapping):
                btype = block.get("type")
            if btype is not None and btype not in allowed_types:
                payload["role"] = "assistant"
                break

    # Drop fields that the 2.0 model doesn't define (extra="forbid" by
    # default on pydantic v2 BaseModel subclasses).
    allowed = set(Msg.model_fields)
    payload = {k: v for k, v in payload.items() if k in allowed}

    # ``name`` is required in 2.0; fall back to role when absent.
    if "name" not in payload:
        payload["name"] = payload.get("role") or "assistant"

    # ``metadata`` must be a dict; legacy sessions may store ``None``.
    if payload.get("metadata") is None:
        payload["metadata"] = {}

    return Msg.model_validate(payload)
