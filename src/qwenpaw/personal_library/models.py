# -*- coding: utf-8 -*-
"""用户个人资料库的领域模型。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


# 用在兼容元数据与物理目录。旧记录继续使用原始智能体 UUID 定位。
PERSONAL_LIBRARY_SCOPE = UUID(int=0)


@dataclass(frozen=True, slots=True)
class PersonalLibraryDocument:
    """本人资料，agent_id 仅定位旧存储分区或用户级目录。"""

    id: UUID
    owner_user_id: UUID
    agent_id: UUID
    relative_path: str
    name: str
    media_type: str
    size: int
    sha256: str
    created_at: datetime
    updated_at: datetime
    source_kind: str = "unknown"
    source_agent_key: str | None = None
    source_conversation_id: UUID | None = None
    version_id: UUID | None = None
    folder_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class PersonalLibraryDocumentContent:
    """资料文本的单次读取结果。"""

    document: PersonalLibraryDocument
    content: str
    offset: int
    next_offset: int | None
    truncated: bool
    knowledge_dependency: dict[str, str] | None = None
