# -*- coding: utf-8 -*-
"""Chat repository for storing chat/session specs."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Optional

from ..models import ChatSpec, ChatsFile, session_storage_identity
from ...channels.schema import DEFAULT_CHANNEL


class BaseChatRepository(ABC):
    """Abstract repository for chat specs persistence."""

    @abstractmethod
    async def load(self) -> ChatsFile:
        """Load all chat specs from storage."""
        raise NotImplementedError

    @abstractmethod
    async def save(self, chats_file: ChatsFile) -> None:
        """Persist all chat specs to storage (should be atomic if possible)."""
        raise NotImplementedError

    # ---- Convenience operations ----

    async def list_chats(self) -> list[ChatSpec]:
        """List all chat specifications."""
        cf = await self.load()
        return cf.chats

    async def get_chat(self, chat_id: str) -> Optional[ChatSpec]:
        """Get chat spec by chat_id (UUID).

        Args:
            chat_id: Chat UUID

        Returns:
            ChatSpec or None if not found
        """
        cf = await self.load()
        for chat in cf.chats:
            if chat.id == chat_id:
                return chat
        return None

    async def get_chat_by_id(
        self,
        session_id: str,
        user_id: str,
        channel: str = DEFAULT_CHANNEL,
    ) -> Optional[ChatSpec]:
        """Get chat spec by session_id and user_id.

        Args:
            session_id: Session identifier (e.g., "discord:alice")
            user_id: User identifier
            channel: Channel identifier

        Returns:
            ChatSpec or None if not found
        """
        import logging

        logger = logging.getLogger(__name__)

        cf = await self.load()

        logger.debug(
            f"get_chat_by_id: Searching in {len(cf.chats)} chats for "
            f"session_id={session_id}, user_id={user_id}, "
            f"channel={channel}",
        )

        for chat in cf.chats:
            if session_storage_identity(
                chat.session_id,
                chat.user_id,
                chat.channel,
            ) == session_storage_identity(session_id, user_id, channel):
                logger.debug(f"get_chat_by_id: Found match: {chat.id}")
                return chat

        logger.debug("get_chat_by_id: No match found")
        return None

    async def upsert_chat(self, spec: ChatSpec) -> None:
        """Insert or update a chat spec.

        Args:
            spec: Chat specification to upsert
        """
        cf = await self.load()
        for i, c in enumerate(cf.chats):
            if c.id == spec.id:
                cf.chats[i] = spec
                break
        else:
            cf.chats.append(spec)
        await self.save(cf)

    async def touch_chat_by_session(
        self,
        session_id: str,
        channel: str,
        user_id: str | None = None,
    ) -> Optional[ChatSpec]:
        """Find and touch the most recent matching chat in one transaction.

        The default file-backed implementation performs exactly one load and
        one save. Repositories with indexed storage may override this method
        with a direct update. For backward compatibility, ``None`` and an
        empty ``user_id`` both disable user filtering.
        """
        cf = await self.load()
        matching = [
            (index, chat)
            for index, chat in enumerate(cf.chats)
            if chat.session_id == session_id
            and chat.channel == channel
            and (
                not user_id
                or session_storage_identity(
                    chat.session_id,
                    chat.user_id,
                    chat.channel,
                )
                == session_storage_identity(session_id, user_id, channel)
            )
        ]
        if not matching:
            return None

        index, existing = max(
            matching,
            key=lambda item: item[1].updated_at,
        )
        touched = existing.model_copy(
            update={"updated_at": datetime.now(timezone.utc)},
        )
        cf.chats[index] = touched
        await self.save(cf)
        return touched

    async def delete_chats(self, chat_ids: list[str]) -> bool:
        """Delete a chat spec by chat_id (UUID).

        Args:
            chat_ids: List of chat IDs

        Returns:
            True if deleted, False if not found
        """
        if not chat_ids:
            return False

        cf = await self.load()
        before = len(cf.chats)
        cf.chats = [c for c in cf.chats if c.id not in chat_ids]
        if len(cf.chats) == before:
            return False
        await self.save(cf)
        return True

    async def filter_chats(
        self,
        user_id: Optional[str] = None,
        channel: Optional[str] = None,
        archived: Optional[bool] = None,
    ) -> list[ChatSpec]:
        """Filter chats by user_id, channel and/or archived status.

        Args:
            user_id: Optional user ID filter
            channel: Optional channel filter
            archived: Optional filter by archived status.
                True = only archived, False = only active, None = all.

        Returns:
            Filtered list of chat specs
        """
        cf = await self.load()
        results = cf.chats

        if user_id is not None:
            results = [c for c in results if c.user_id == user_id]

        if channel is not None:
            results = [c for c in results if c.channel == channel]

        if archived is not None:
            results = [c for c in results if c.archived == archived]

        return results
