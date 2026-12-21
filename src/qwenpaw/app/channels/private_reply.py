# -*- coding: utf-8 -*-
"""A Console turn may also answer the private conversation that opened it."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ...config import load_config
from ...schemas import AgentResponse, TextContent
from ..auth import is_loopback_ip, resolve_client_ip
from ..chats.resolver import is_app_owned_chat

logger = logging.getLogger(__name__)


def _quote_question(question, received_at, language):
    labels = {
        "zh": "你的消息",
        "ja": "あなたのメッセージ",
        "ru": "Ваше сообщение",
        "pt": "Sua mensagem",
        "id": "Pesan Anda",
        "vi": "Tin nhắn của bạn",
    }
    label = labels.get(language.split("-")[0], "Your message")
    try:
        zone = ZoneInfo(load_config().user_timezone or "UTC")
        label += received_at.astimezone(zone).strftime(" · %H:%M")
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("Private reply omitted time for invalid timezone")
    return f"({label})\n{question.strip()}"


def console_operator(request):
    """Use the host's authenticated operator or the direct local Console."""
    return bool(
        request
        and (
            getattr(request.state, "user", None)
            or (
                request.client
                and is_loopback_ip(request.client.host)
                and is_loopback_ip(resolve_client_ip(request))
            )
        ),
    )


@dataclass(frozen=True)
class PrivateReplyTarget:
    """Native addressing only. Never retain a webhook, message handle or body."""

    channel: str
    source: tuple[str, str]
    session_id: str
    user_id: str
    actor: str
    conversation_id: str
    id: str = field(default_factory=lambda: uuid4().hex, compare=False)

    @classmethod
    def from_input(cls, envelope):
        source, route = envelope.source, envelope.route
        conversation = route.fields.get("conversation_id", "")
        if (
            not route.is_private
            or route.fields.get("thread_id")
            or route.fields.get("_sdk_private_reply") is not True
            or not source.actor
            or not source.session_user
            or not source.conversation
            or source.sender != source.session_user
        ):
            return None
        return cls(
            source.channel,
            (source.account, source.generation),
            source.conversation,
            source.session_user,
            source.actor,
            conversation,
        )

    def matches(self, chat):
        """The chat must still belong to the original user's native session."""
        return (
            chat is not None
            and not is_app_owned_chat(chat)
            and chat.source == "chat"
            and (chat.channel, chat.user_id, chat.session_id)
            == (self.channel, self.user_id, self.session_id)
        )

    async def send_text(self, channel, text):
        # Some drivers use a shortened session key. Keep the full destination
        # alongside it so they can verify the original private conversation.
        target = channel.to_handle_from_target(
            user_id=self.user_id,
            session_id=self.session_id,
        )
        meta = {
            "user_id": self.user_id,
            "session_id": self.session_id,
            "is_group": False,
            "acl_sender_id": self.actor,
        }
        if self.conversation_id:
            meta["conversation_id"] = self.conversation_id
        await channel.send_content_parts(
            target,
            [TextContent(text=text)],
            meta,
        )
        if meta.get("_reply_unknown"):
            return "unknown"
        return "failed" if meta.get("_reply_failed") else "sent"


async def resolve_private_reply(workspace, channel_id, chat_id, request):
    """Resolve a pre-existing native binding without accepting a client recipient."""
    if (
        not channel_id
        or channel_id == "console"
        or not console_operator(request)
    ):
        return None
    channel = await workspace.channel_manager.get_channel(channel_id)
    if channel is None:
        return None
    return await channel.private_reply_target(chat_id)


@dataclass(frozen=True)
class PrivateReply:
    """One Console submission's verified destination and optional user quote."""

    target: PrivateReplyTarget | None
    chat_id: str
    received_at: datetime
    question: str | None

    async def send(self, workspace, response: AgentResponse):
        if self.target is None:
            return "failed"
        message = response.final_answer
        if message is None:
            return "skipped"
        text = "\n".join(
            part.text
            for part in message.content
            if isinstance(part, TextContent) and part.text
        )
        if not text.strip():
            return "skipped"
        channel = await workspace.channel_manager.get_channel(
            self.target.channel,
        )
        if channel is None:
            return "failed"
        return await channel.send_private_reply(self, message, text)

    def render(self, text, language):
        if not self.question:
            return text
        quote = _quote_question(self.question, self.received_at, language)
        return f"{quote}\n\n================\n\n{text}"
