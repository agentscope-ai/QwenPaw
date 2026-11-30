# -*- coding: utf-8 -*-
"""只读个人资料库工具；身份和 Agent 均由运行时闭包固定。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import UUID

from ...knowledge_base.dependencies import knowledge_dependency, only_enterprise_dependencies
from ...personal_library.service import PersonalLibraryNotFound, PersonalLibraryService


def enabled_personal_library_tools(agent_config) -> set[str]:
    configured = getattr(getattr(agent_config, "tools", None), "builtin_tools", {}) or {}
    return {
        name for name in ("personal_library_search", "personal_library_read")
        if getattr(configured.get(name), "enabled", True)
    }


def build_personal_library_tools(
    *,
    service: PersonalLibraryService,
    owner_user_id: UUID,
    agent_key: str,
    claim_access: Callable[..., Awaitable[bool]] | None = None,
):
    """创建仅搜索、读取的工具，绝不向模型暴露用户或 Agent 参数。"""

    async def personal_library_search(query: str, max_results: int = 5) -> list[dict[str, object]]:
        """只读搜索已授权的资料。使用返回的 document_id 和 offset 阅读命中段落。"""
        hits = await service.search_text(owner_user_id=owner_user_id, agent_key=None, query=query, max_results=max_results)
        if hits and claim_access is not None:
            dependencies = tuple(dep for hit in hits if (dep := knowledge_dependency(hit)))
            if not await claim_access(
                knowledge_dependencies=dependencies,
                keep_private=not only_enterprise_dependencies(dependencies, len(hits)),
            ):
                return []
        return [
            {
                "document_id": str(hit.document.id),
                "relative_path": hit.document.relative_path,
                "excerpt": hit.excerpt,
                "score": hit.score,
                "match_source": hit.match_source,
                "matched_terms": list(hit.matched_terms),
                "offset": hit.offset,
            }
            for hit in hits
        ]

    async def personal_library_read(document_id: str, offset: int = 0, limit: int = 65_536) -> dict[str, object]:
        """只读分页读取个人资料库文本。offset 为提取后正文的 UTF-8 字节偏移。"""
        content = await service.read_text_for_agent(owner_user_id=owner_user_id, agent_key=agent_key, document_id=UUID(document_id), offset=offset, limit=limit)
        dependency = knowledge_dependency(content)
        dependencies = (dependency,) if dependency else ()
        if claim_access is not None and not await claim_access(
            knowledge_dependencies=dependencies,
            keep_private=not only_enterprise_dependencies(dependencies, 1),
        ):
            raise PersonalLibraryNotFound("private_library_requires_private_chat")
        return {"document_id": str(content.document.id), "relative_path": content.document.relative_path, "content": content.content, "offset": content.offset, "next_offset": content.next_offset, "truncated": content.truncated}

    return [personal_library_search, personal_library_read]
