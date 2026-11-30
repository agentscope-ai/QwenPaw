# -*- coding: utf-8 -*-
"""可重建的资料倒排索引；不承担资料归属或访问授权。"""

from __future__ import annotations

import json
import sqlite3
import threading
import unicodedata
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from ..utils.path_safety import is_link_or_junction
from .paths import PersonalLibraryPathDenied
from .search_index import PersonalLibrarySearchIndex

# 固定数量的锁避免用户/智能体数量增长导致常驻锁表无限增长。
_LOCKS = tuple(threading.RLock() for _ in range(64))
_MAX_DOCUMENT_POSTINGS = 65_536
_FULL_SCAN_TOKEN = "\x00full-body"


def search_grams(text: str) -> set[str]:
    """字符及双字片段支持中英文子串召回；最终相关性由服务层验证。"""
    text = unicodedata.normalize("NFKC", text).casefold()
    return {char for char in text if not char.isspace()} | {
        text[i : i + 2] for i in range(len(text) - 1) if not text[i : i + 2].isspace()
    }


def _document_postings(text: str) -> set[str]:
    """限制倒排大小，超限文件由正文验证，避免漏掉未入倒排的词。"""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    tokens: set[str] = set()
    previous = ""
    for char in normalized:
        if not char.isspace():
            tokens.add(char)
        if previous:
            pair = previous + char
            if not pair.isspace():
                tokens.add(pair)
        if len(tokens) > _MAX_DOCUMENT_POSTINGS:
            return {_FULL_SCAN_TOKEN}
        previous = char
    return tokens


class LibraryIndexStore:
    def __init__(self, working_dir: Path, owner_id: UUID, agent_id: UUID):
        # 索引放在上传根目录之外，用户上传文件名不能覆盖索引数据库。
        root = Path(working_dir).resolve()
        current = root
        for component in ("personal_library_indexes", str(owner_id), str(agent_id)):
            current /= component
            if is_link_or_junction(current):
                raise PersonalLibraryPathDenied("library_index_symlink_denied")
            current.mkdir(exist_ok=True)
        self.path = current / "search.sqlite3"
        if any(
            is_link_or_junction(Path(str(self.path) + suffix))
            for suffix in ("", "-journal", "-wal", "-shm")
        ):
            raise PersonalLibraryPathDenied("library_index_symlink_denied")
        self.lock = _LOCKS[hash(str(self.path)) % len(_LOCKS)]

    @contextmanager
    def connection(self):
        with self.lock, closing(sqlite3.connect(self.path, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                conn.execute("""CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY, version INTEGER NOT NULL,
                    sha256 TEXT NOT NULL, relative_path TEXT NOT NULL,
                    size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
                    status TEXT NOT NULL, indexed_characters INTEGER NOT NULL,
                    updated_at TEXT NOT NULL, payload TEXT
                )""")
                conn.execute("""CREATE TABLE IF NOT EXISTS postings (
                    token TEXT NOT NULL, document_id TEXT NOT NULL,
                    PRIMARY KEY (token, document_id)
                ) WITHOUT ROWID""")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS postings_document ON postings(document_id)"
                )
                yield conn

    def metadata(self) -> dict[str, dict]:
        with self.connection() as conn:
            return {
                row["id"]: dict(row)
                for row in conn.execute(
                    "SELECT id, version, sha256, relative_path, size, mtime_ns, status, indexed_characters, updated_at FROM documents"
                )
            }

    def save(
        self,
        document,
        *,
        version: int,
        size: int,
        mtime_ns: int,
        status: str,
        index: PersonalLibrarySearchIndex | None,
    ) -> bool:
        payload = (
            json.dumps(index.to_json_dict(), ensure_ascii=False) if index else None
        )
        tokens = _document_postings(index.content) if index else set()
        with self.connection() as conn:
            # 与删除事务串行，避免其他进程在检查标记后重新写入已删资料。
            conn.execute("BEGIN IMMEDIATE")
            if self.is_retired(str(document.id)):
                return False
            conn.execute(
                "DELETE FROM postings WHERE document_id = ?", (str(document.id),)
            )
            conn.execute(
                """INSERT OR REPLACE INTO documents
                (id, version, sha256, relative_path, size, mtime_ns, status, indexed_characters, updated_at, payload)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(document.id),
                    version,
                    document.sha256,
                    document.relative_path,
                    size,
                    mtime_ns,
                    status,
                    len(index.content) if index else 0,
                    datetime.now(UTC).isoformat(),
                    payload,
                ),
            )
            conn.executemany(
                "INSERT INTO postings (token, document_id) VALUES (?, ?)",
                ((token, str(document.id)) for token in tokens),
            )
        return True

    def load(self, document_id: str) -> PersonalLibrarySearchIndex | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT payload FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
            return (
                PersonalLibrarySearchIndex.from_json_dict(json.loads(row[0]))
                if row and row[0]
                else None
            )

    def candidates(self, terms: list[str]) -> set[str]:
        tokens: set[str] = set()
        for term in terms:
            grams = search_grams(term)
            # 长词仅使用双字片段，避免单个常见汉字召回整个资料库。
            tokens.update(token for token in grams if len(token) == 2 or len(term) == 1)
        if not tokens:
            return set()
        tokens.add(_FULL_SCAN_TOKEN)
        with self.connection() as conn:
            placeholders = ",".join("?" for _ in tokens)
            return {
                row[0]
                for row in conn.execute(
                    f"SELECT DISTINCT document_id FROM postings WHERE token IN ({placeholders})",
                    tuple(tokens),
                )
            }

    def delete(self, document_id: str):
        """仅清除派生缓存，允许仍然有效的资料重新建立索引。"""
        with self.connection() as conn:
            conn.execute("DELETE FROM postings WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))

    def _retired_path(self, document_id: str) -> Path:
        identifier = str(UUID(document_id))
        marker = self.path.parent / f"deleted-{identifier}.marker"
        if is_link_or_junction(self.path.parent) or is_link_or_junction(marker):
            raise PersonalLibraryPathDenied("library_index_symlink_denied")
        return marker

    def is_retired(self, document_id: str) -> bool:
        """删除标记独立于可重建的 SQLite，修复索引也不能复活旧任务。"""
        marker = self._retired_path(document_id)
        if marker.exists() and not marker.is_file():
            raise PersonalLibraryPathDenied("library_index_marker_invalid")
        return marker.exists()

    def retire(self, document_id: str) -> None:
        """永久阻止该资料 ID 回写，并物理回收索引空闲页。"""
        with self.lock:
            marker = self._retired_path(document_id)
            try:
                with marker.open("xb"):
                    pass
            except FileExistsError:
                if not self.is_retired(document_id):
                    raise PersonalLibraryPathDenied("library_index_marker_invalid")
            with self.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM postings WHERE document_id = ?", (document_id,))
                conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
                conn.commit()
                # DELETE 只释放数据库内部页；VACUUM 才把空间交还文件系统。
                if conn.execute("PRAGMA freelist_count").fetchone()[0]:
                    conn.execute("VACUUM")

    def repair(self):
        """显式重建时隔离损坏的派生数据库，保留诊断副本及所有原文件。"""
        with self.lock:
            try:
                with self.connection() as conn:
                    result = conn.execute("PRAGMA quick_check").fetchone()[0]
                    if result != "ok":
                        raise sqlite3.DatabaseError("index_corrupt")
            except sqlite3.DatabaseError:
                self.path.replace(
                    self.path.with_name(f"search.broken-{uuid4().hex}.sqlite3")
                )
                with self.connection():
                    pass
