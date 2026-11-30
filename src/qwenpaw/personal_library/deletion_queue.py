# -*- coding: utf-8 -*-
"""持久化删除清理意图；只有数据库确认退休后才允许处理文件。"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from uuid import UUID

from ..utils.path_safety import is_link_or_junction
from ..knowledge_base.legacy_storage import library_copies
from .models import PersonalLibraryDocument


class LibraryDeletionQueue:
    """小型重试清单不保存正文，不扫描或删除未明确确认的旧资料。"""

    def __init__(self, working_dir: Path):
        self.root = working_dir.resolve()
        self.cursor = ""

    @staticmethod
    def _sync_directory(directory: Path) -> None:
        if os.name != "nt":
            descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    def _directory(self, owner: UUID | None = None, *, create=False) -> Path:
        parts = ["user_libraries", ".deletions"]
        if owner is not None:
            parts.append(str(owner))
        directory = self.root
        for part in parts:
            directory /= part
            if is_link_or_junction(directory):
                raise ValueError("unsafe_library_deletion_queue")
            if create:
                directory.mkdir(exist_ok=True)
                self._sync_directory(directory.parent)
        return directory

    def _path(self, owner: UUID, document_id: UUID, *, create=False) -> Path:
        path = self._directory(owner, create=create) / f"{document_id}.json"
        if is_link_or_junction(path):
            raise ValueError("unsafe_library_deletion_queue")
        return path

    def save(self, document: PersonalLibraryDocument) -> None:
        path = self._path(document.owner_user_id, document.id, create=True)
        signatures = {}
        for kind, source in library_copies(
            self.root,
            document.owner_user_id,
            document.agent_id,
            document.relative_path,
        ).items():
            try:
                info = source.stat()
            except FileNotFoundError:
                signatures[kind] = None
            else:
                signatures[kind] = [
                    info.st_dev,
                    info.st_ino,
                    info.st_size,
                    info.st_mtime_ns,
                ]
        payload = json.dumps(
            {"document": asdict(document), "files": signatures},
            default=str,
            ensure_ascii=False,
        )
        with tempfile.NamedTemporaryFile(
            dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(payload.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temporary, path)
                self._sync_directory(path.parent)
            finally:
                stream.close()
                temporary.unlink(missing_ok=True)

    def _load(self, owner: UUID, document_id: UUID) -> dict | None:
        path = self._path(owner, document_id)
        try:
            with path.open("rb") as stream:
                raw = stream.read(16_385)
        except FileNotFoundError:
            return None
        if len(raw) > 16_384:
            raise ValueError("invalid_library_deletion_record")
        return json.loads(raw)

    def read(
        self, owner: UUID, document_id: UUID
    ) -> PersonalLibraryDocument | None:
        payload = self._load(owner, document_id)
        if payload is None:
            return None
        data = payload["document"]
        for field in (
            "id",
            "owner_user_id",
            "agent_id",
            "source_conversation_id",
            "version_id",
            "folder_id",
        ):
            if data.get(field) is not None:
                data[field] = UUID(data[field])
        for field in ("created_at", "updated_at"):
            data[field] = datetime.fromisoformat(data[field])
        document = PersonalLibraryDocument(**data)
        if (
            document.id != document_id
            or document.owner_user_id != owner
            or not re.fullmatch(r"[0-9a-f]{64}", document.sha256)
            or not isinstance(document.size, int)
            or document.size < 0
        ):
            raise ValueError("invalid_library_deletion_record")
        return document

    def signatures(self, document: PersonalLibraryDocument) -> dict:
        payload = self._load(document.owner_user_id, document.id)
        if payload is None:
            raise ValueError("missing_library_deletion_record")
        return payload["files"]

    def remove(self, document: PersonalLibraryDocument) -> None:
        self._path(document.owner_user_id, document.id).unlink(missing_ok=True)

    def pending(self, limit: int = 10) -> list[tuple[UUID, UUID]]:
        root = self._directory()
        if not root.exists():
            return []
        candidates = []
        for directory in root.iterdir():
            if is_link_or_junction(directory) or not directory.is_dir():
                continue
            try:
                owner = UUID(directory.name)
            except ValueError:
                continue
            if str(owner) != directory.name:
                continue
            for path in directory.glob("*.json"):
                if is_link_or_junction(path) or not path.is_file():
                    continue
                try:
                    document_id = UUID(path.stem)
                except ValueError:
                    continue
                if str(document_id) == path.stem:
                    candidates.append(
                        (f"{owner}/{document_id}", owner, document_id)
                    )
        ordered = sorted(candidates)
        rotated = [item for item in ordered if item[0] > self.cursor]
        rotated += [item for item in ordered if item[0] <= self.cursor]
        selected = rotated[:limit]
        if selected:
            self.cursor = selected[-1][0]
        return [(owner, document_id) for _, owner, document_id in selected]
