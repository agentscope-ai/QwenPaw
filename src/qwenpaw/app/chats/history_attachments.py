# -*- coding: utf-8 -*-
"""Versioned reads of Console uploads referenced by a visible user message."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4


_URL_FIELDS = {
    "file": "file_url",
    "image": "image_url",
    "video": "video_url",
    "audio": "data",
}
_UPLOAD_NAME = re.compile(r"(?P<new>v2-)?[0-9a-f]{32}_(?P<name>[\w.\-]+)\Z")
_SECTION_TITLE = re.compile(
    r"^[ \t]{0,3}(?:#{1,6}[ \t]+|(?:chapter|section)[ \t]+\d+\b|"
    r"第[零〇一二三四五六七八九十百千万两\d]{1,12}(?:部分|[章节篇部]))[^\r\n]{0,100}\r?$",
    re.MULTILINE | re.IGNORECASE,
)
_TEXT_EXTENSIONS = {
    ".txt",
    ".env",
    ".json",
    ".yaml",
    ".yml",
    ".md",
    ".csv",
    ".xml",
    ".toml",
    ".ini",
    ".log",
}


def attachment_info(block):
    url = block.get(_URL_FIELDS.get(block.get("type"), ""))
    if not isinstance(url, str) or not url or "\0" in url:
        return None
    if "://" in url or url.startswith("data:") or len(url) > 8192:
        return None
    path = Path(url)
    match = _UPLOAD_NAME.fullmatch(path.name)
    name = match["name"] if match else path.name
    return path, name


def console_upload_name(url):
    info = attachment_info({"type": "file", "file_url": url})
    if info and _UPLOAD_NAME.fullmatch(info[0].name):
        return info[1]
    return None


@contextmanager
def _catalog(workspace):
    # This workspace catalog contains only host-issued upload receipts;
    # conversation/branch visibility is independently checked before lookup.
    with closing(
        sqlite3.connect(Path(workspace) / "transcript_uploads.db", timeout=10)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE IF NOT EXISTS uploads (stored_name TEXT PRIMARY KEY, "
            "directory TEXT NOT NULL, name TEXT NOT NULL, mime TEXT NOT NULL, "
            "size INTEGER NOT NULL, digest TEXT NOT NULL, version TEXT NOT NULL, "
            "file_stat TEXT NOT NULL, encoding TEXT NOT NULL, public_text TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS upload_grants (stored_name TEXT, storage_id TEXT, "
            "turn_id TEXT, message_id TEXT, PRIMARY KEY(stored_name,storage_id,turn_id,message_id))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS indexed_chats (storage_id TEXT PRIMARY KEY)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS upload_sections "
            "(stored_name TEXT PRIMARY KEY, sections TEXT NOT NULL)"
        )
        with db:
            yield db


def _stamp(info):
    return ":".join(
        str(value)
        for value in (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
    )


def _receipt(db, workspace, path, name, mime, data, info, version):
    from .harness_history import redact_public_text

    digest = hashlib.sha256(data).hexdigest()
    try:
        text = data.decode("utf-8-sig")
        if "\0" in text or any(
            ord(c) < 32 and c not in "\t\n\r\f" for c in text
        ):
            text = None
    except UnicodeDecodeError:
        text = None
    if data.startswith(b"%PDF-") and b"%%EOF" in data[-1024:]:
        text = None
    encoding = "text" if text is not None else "base64"
    if text is None and (
        data.startswith((b"\xff\xfe", b"\xfe\xff"))
        or mime.startswith("text/")
        or (mimetypes.guess_type(name)[0] or "").startswith("text/")
        or Path(name).suffix.lower() in _TEXT_EXTENSIONS
    ):
        encoding = "unsupported-text"
    directory = os.path.relpath(path.parent, workspace)
    public_text = redact_public_text(text) if text is not None else None
    inserted = db.execute(
        "INSERT INTO uploads VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(stored_name) DO NOTHING",
        (
            path.name,
            directory,
            name,
            mime,
            len(data),
            digest,
            version,
            _stamp(info),
            encoding,
            public_text,
        ),
    )
    if inserted.rowcount and public_text is not None:
        _save_sections(db, path.name, public_text)


def _save_sections(db, name, public_text):
    from itertools import islice

    sections = [
        {"heading": match.group().strip(), "offset": match.start()}
        for match in islice(_SECTION_TITLE.finditer(public_text), 16)
    ]
    db.execute(
        "INSERT OR IGNORE INTO upload_sections VALUES (?,?)",
        (name, json.dumps(sections, ensure_ascii=False)),
    )
    return sections


def save_console_upload(workspace, media_dir, name, mime, data):
    directory = Path(media_dir).resolve()
    # The suffix may contain multibyte characters; honour the filesystem's
    # component limit while retaining the full display name in the receipt.
    suffix = name.encode("utf-8")[:218].decode("utf-8", errors="ignore")
    path = directory / f"v2-{uuid4().hex}_{suffix}"
    with path.open("xb") as output:
        try:
            output.write(data)
            output.flush()
            with _catalog(workspace) as db:
                _receipt(
                    db,
                    workspace,
                    path,
                    name,
                    mime or "application/octet-stream",
                    data,
                    os.fstat(output.fileno()),
                    "uploaded",
                )
        except BaseException:
            output.close()
            path.unlink(missing_ok=True)
            raise
    return path


def index_existing_uploads(workspace, transcript, storage_id):
    """Attribute pre-upgrade uploads using the existing chat before admitting writes."""
    with _catalog(workspace) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute(
            "SELECT 1 FROM indexed_chats WHERE storage_id=?", (storage_id,)
        ).fetchone():
            return
        rows = transcript.execute(
            "SELECT m.turn_id,m.message_id,b.payload_json FROM transcript_sessions s "
            "JOIN transcript_messages m USING(session_id) JOIN transcript_blocks b USING(session_id,message_id) "
            "WHERE s.channel='console' AND s.storage_id=? AND m.role='user' "
            "AND b.kind IN ('file','image','audio','video') AND b.byte_length<=16384",
            (storage_id,),
        )
        for turn, message, payload in rows:
            info = attachment_info(json.loads(payload))
            match = _UPLOAD_NAME.fullmatch(info[0].name) if info else None
            if match and not match["new"]:
                db.execute(
                    "INSERT OR IGNORE INTO upload_grants VALUES (?,?,?,?)",
                    (info[0].name, storage_id, turn, message),
                )
        db.execute("INSERT INTO indexed_chats VALUES (?)", (storage_id,))


def bind_uploads(workspace, blocks, source, *, fork_from=None):
    """Bind the first sent upload to its chat; a fork copies proven message grants."""
    names = []
    for block in blocks:
        info = attachment_info(block)
        if info is not None and _UPLOAD_NAME.fullmatch(info[0].name):
            names.append(info[0].name)
    if not names:
        return
    storage_id, turn_id, message_id = source
    with _catalog(workspace) as db:
        db.execute("BEGIN IMMEDIATE")
        for name in names:
            if fork_from:
                allowed = db.execute(
                    "SELECT 1 FROM upload_grants WHERE stored_name=? AND storage_id=? "
                    "AND turn_id=? AND message_id=?",
                    (name, fork_from, turn_id, message_id),
                ).fetchone()
            else:
                allowed = db.execute(
                    "SELECT (EXISTS(SELECT 1 FROM uploads WHERE stored_name=? AND version='uploaded') "
                    "AND NOT EXISTS(SELECT 1 FROM upload_grants WHERE stored_name=?)) "
                    "OR EXISTS(SELECT 1 FROM upload_grants WHERE stored_name=? AND storage_id=?)",
                    (name, name, name, storage_id),
                ).fetchone()[0]
            if allowed:
                db.execute(
                    "INSERT OR IGNORE INTO upload_grants VALUES (?,?,?,?)",
                    (name, *source),
                )


def _open_file(path):
    # Never follow an upload symlink or block on a device/fifo.
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    if path.is_symlink():
        raise ValueError("Attachment source is unavailable")
    handle = os.fdopen(os.open(path, flags), "rb")
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        handle.close()
        raise ValueError("Attachment source is unavailable")
    return handle


_META = (
    "stored_name,directory,name,mime,size,digest,version,file_stat,encoding"
)


def _descriptor(row):
    return {
        "name": row["name"],
        "media_type": row["mime"],
        "size": row["size"],
        "version": row["version"],
        "source_sha256": row["digest"],
        "encoding": row["encoding"],
    }


def read_attachment(
    workspace, block, *, source, query="", offset=0, describe=False
):
    from .harness_history import redact_public_text

    info = attachment_info(block)
    if info is None:
        raise ValueError("Attachment location is unavailable")
    supplied, name = info
    match = _UPLOAD_NAME.fullmatch(supplied.name)
    if match is None:
        if describe:
            return {"name": redact_public_text(name), "version": "unavailable"}
        raise ValueError("This attachment has no attributable Console upload")
    with _catalog(workspace) as db:
        authorized = db.execute(
            "SELECT 1 FROM upload_grants WHERE stored_name=? AND storage_id=? "
            "AND turn_id=? AND message_id=?",
            (supplied.name, *source),
        ).fetchone()
        if not authorized:
            raise ValueError("Attachment is unavailable in this chat")
        sql = f"SELECT {_META} FROM uploads WHERE stored_name=?"
        row = db.execute(sql, (supplied.name,)).fetchone()
        if row is None and match["new"]:
            raise ValueError("Attachment upload receipt is unavailable")
        directory = Path(workspace) / (row["directory"] if row else "media")
        if directory.resolve() != Path(os.path.abspath(directory)):
            raise ValueError("Attachment upload directory changed")
        path = directory.resolve() / supplied.name
        if supplied != Path(supplied.name) and supplied != path:
            raise ValueError(
                "Attachment is outside its recorded upload directory"
            )
        if describe:
            if row:
                return _descriptor(row)
            return {"name": name, "version": "legacy-unverified"}
        from ...security.tool_guard.guardians.file_guardian import (
            FilePathToolGuardian,
            _normalize_path,
        )

        guardian = FilePathToolGuardian()
        if guardian._is_sensitive(_normalize_path(str(path))):
            raise ValueError("Attachment access is restricted")
        try:
            handle = _open_file(path)
        except OSError as exc:
            raise ValueError("Attachment file is unavailable") from exc
        with handle:
            before = os.fstat(handle.fileno())
            if row is None:
                if before.st_nlink != 1:
                    raise ValueError("Legacy attachment source is unavailable")
                data = handle.read()
                if _stamp(os.fstat(handle.fileno())) != _stamp(before):
                    raise ValueError("Attachment changed while reading")
                _receipt(
                    db,
                    workspace,
                    path,
                    name,
                    mimetypes.guess_type(name)[0]
                    or "application/octet-stream",
                    data,
                    before,
                    "legacy-pinned",
                )
                row = db.execute(sql, (path.name,)).fetchone()
            if _stamp(before) != row["file_stat"]:
                handle.seek(0)
                digest = hashlib.sha256()
                for piece in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(piece)
                if digest.hexdigest() != row["digest"]:
                    raise ValueError(
                        "Attachment differs from its recorded version"
                    )
            result = _descriptor(row)
            if row["encoding"] == "text":
                size, at, piece = db.execute(
                    "SELECT length(public_text), instr(substr(public_text,?),?), "
                    "substr(public_text,?,2048) FROM uploads WHERE stored_name=?",
                    (offset + 1, query, offset + 1, path.name),
                ).fetchone()
                if offset > size:
                    raise ValueError(
                        "Attachment offset exceeds its text length"
                    )
                if query:
                    match_at = offset + at - 1 if at else None
                    result.update(
                        match_offset=match_at, offset_unit="characters"
                    )
                    if match_at is not None:
                        start = max(0, match_at - 48)
                        excerpt = db.execute(
                            "SELECT substr(public_text,?,?) FROM uploads WHERE stored_name=?",
                            (start + 1, len(query) + 144, path.name),
                        ).fetchone()[0]
                        result.update(
                            excerpt=excerpt,
                            offset=start,
                            next_offset=match_at + len(query),
                        )
                    else:
                        result.update(next_offset=None)
                else:
                    end = offset + len(piece)
                    result.update(
                        text=piece,
                        offset=offset,
                        offset_unit="characters",
                        next_offset=end if end < size else None,
                    )
                if size > 2048 and (
                    (query and not at) or (not query and offset == 0)
                ):
                    stored = db.execute(
                        "SELECT sections FROM upload_sections WHERE stored_name=?",
                        (path.name,),
                    ).fetchone()
                    if stored:
                        sections = json.loads(stored[0])
                    else:
                        # Older receipts have the same versioned, redacted text.
                        original = db.execute(
                            "SELECT public_text FROM uploads WHERE stored_name=?",
                            (path.name,),
                        ).fetchone()[0]
                        sections = _save_sections(db, path.name, original)
                    if sections:
                        result["section_offsets"] = sections
                returned = result.get("excerpt", result.get("text"))
                result["returned_range"] = (
                    [result["offset"], result["offset"] + len(returned)]
                    if returned is not None else None
                )
            elif row["encoding"] == "base64":
                if query or offset > row["size"]:
                    raise ValueError(
                        "Binary attachments support byte offsets only"
                    )
                handle.seek(offset)
                piece = handle.read(8192)
                end = offset + len(piece)
                result.update(
                    data=base64.b64encode(piece).decode("ascii"),
                    offset=offset,
                    offset_unit="bytes",
                    returned_range=[offset, end],
                    next_offset=end if end < row["size"] else None,
                )
            else:
                raise ValueError(
                    "This text attachment has an unsupported encoding"
                )
            if _stamp(os.fstat(handle.fileno())) != _stamp(before):
                raise ValueError("Attachment changed while reading")
            return result
