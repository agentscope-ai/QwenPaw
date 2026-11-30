"""对话文件引用：所有来源均在读取时按可信身份重新校验。"""
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException

from ..access.agent_repository import agent_database_id
from ..knowledge_base.dependencies import knowledge_dependency
from ..knowledge_base.file_policy import is_image_document
from ..personal_library.content_extractor import SEARCHABLE_EXTENSIONS, extract_searchable_text
from ..utils.io_utils import run_sync_io

PROFILE_FILES = frozenset({"AGENTS.md", "SOUL.md", "PROFILE.md", "MEMORY.md", "HEARTBEAT.md", "BOOTSTRAP.md"})
TEXT_SUFFIXES = frozenset("." + extension for extension in SEARCHABLE_EXTENSIONS)
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"})
REFERENCE_SUFFIXES = TEXT_SUFFIXES | IMAGE_SUFFIXES
SOURCES = ("temporary", "personal_library", "agent_profile", "artifact")


class ChatFileReferences:
    def __init__(self, *, owner, agent_key, conversation_id, profile_root, library, attachments, artifacts):
        self.owner = owner
        self.agent_key = agent_key
        self.conversation = UUID(conversation_id) if conversation_id else None
        self.root = Path(profile_root).resolve()
        self.library = library
        self.attachments = attachments
        self.artifacts = artifacts

    def _temporary_allowed(self, record):
        return (record is not None and record.owner_user_id == self.owner
                and record.agent_id == agent_database_id(self.agent_key)
                and record.conversation_id in {None, self.conversation}
                and record.lifecycle == "temporary")

    def _profile_path(self, name):
        if name not in PROFILE_FILES:
            raise ValueError("invalid_profile")
        path = self.root / name
        if path.is_symlink() or not path.resolve().is_relative_to(self.root) or not path.is_file():
            raise FileNotFoundError(name)
        return path

    @staticmethod
    def _entry(source, identifier, name, relative_path):
        return {"source": source, "id": str(identifier), "name": name, "relative_path": relative_path}

    async def catalog(self):
        items = []
        if self.attachments is not None:
            records = await self.attachments.list_owned_attachments(owner_user_id=self.owner,
                agent_id=agent_database_id(self.agent_key), lifecycle="temporary")
            for record in records:
                if (self._temporary_allowed(record)
                        and Path(record.original_name).suffix.lower() in TEXT_SUFFIXES
                        and not is_image_document(record.original_name, getattr(record, "media_type", None))):
                    path = Path(record.storage_key)
                    if path.is_file() and not path.is_symlink():
                        items.append(self._entry("temporary", record.id, record.original_name, record.original_name))
        if self.library is not None:
            for doc in await self.library.reference_documents(owner_user_id=self.owner, agent_key=self.agent_key):
                if not is_image_document(doc.name, getattr(doc, "media_type", None)):
                    items.append(self._entry("personal_library", doc.id, doc.name, doc.name))
        for name in sorted(PROFILE_FILES):
            try:
                self._profile_path(name)
                items.append(self._entry("agent_profile", name, name, name))
            except (ValueError, OSError):
                continue
        # 历史 artifact 引用仍由 resolve 鉴权读取，新候选统一来自知识库。
        return items

    async def resolve(self, refs):
        if not isinstance(refs, list) or len(refs) > 5:
            raise HTTPException(400, "invalid_file_references")
        result, seen = [], set()
        for ref in refs:
            if (not isinstance(ref, dict) or set(ref) != {"source", "id"}
                    or ref.get("source") not in SOURCES or not isinstance(ref.get("id"), str)):
                raise HTTPException(400, "invalid_file_references")
            source, identifier = ref["source"], ref["id"]
            if (source, identifier) in seen:
                continue
            seen.add((source, identifier))
            dependency = None
            try:
                if source == "personal_library":
                    if self.library is None:
                        raise FileNotFoundError(identifier)
                    doc = await self.library.read_text_for_agent(owner_user_id=self.owner,
                        agent_key=self.agent_key, document_id=UUID(identifier), limit=65_536)
                    reference = {**self._entry(source, identifier, doc.document.name, doc.document.relative_path),
                        "content": doc.content, "truncated": doc.truncated}
                    if dependency := knowledge_dependency(doc):
                        reference["knowledge_dependency"] = dependency
                    result.append(reference)
                    continue
                if source == "agent_profile":
                    path = self._profile_path(identifier)
                    name = identifier
                elif source == "temporary":
                    record = await self.attachments.get_attachment(attachment_id=UUID(identifier), owner_user_id=self.owner)
                    if not self._temporary_allowed(record):
                        raise FileNotFoundError(identifier)
                    path, name = Path(record.storage_key), record.original_name
                else:
                    record, path = await self.artifacts.download_path(owner_user_id=self.owner,
                        agent_key=self.agent_key, artifact_id=UUID(identifier), action="reference")
                    name = record.original_name
                    dependency = knowledge_dependency(record)
                if Path(name).suffix.lower() not in REFERENCE_SUFFIXES or path.is_symlink():
                    raise ValueError("unsupported_reference")
                if Path(name).suffix.lower() in IMAGE_SUFFIXES:
                    content = f"Image file: {name}\nUse view_image to inspect the authorized local file: {path}"
                else:
                    content = await run_sync_io(extract_searchable_text, path)
                reference = {**self._entry(source, identifier, name, name),
                    "content": content[:65_536], "truncated": len(content) > 65_536}
                if dependency:
                    reference["knowledge_dependency"] = dependency
                result.append(reference)
            except (ValueError, OSError, PermissionError) as exc:
                raise HTTPException(404, "file_reference_unavailable") from exc
        return result
