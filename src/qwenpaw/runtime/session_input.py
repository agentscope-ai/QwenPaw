# -*- coding: utf-8 -*-
"""Addressed session input and process-local admission receipts."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, PrivateAttr

from ..schemas import AgentRequest, Message

MAX_NOTICE_BYTES = 4096


def agent_request_text(actor: str, text: str) -> str:
    """Label an authored request with the caller identified by the host."""
    prefix = f"[Agent {actor} requesting] "
    return prefix + text.removeprefix(prefix)


def reply_scope(metadata):
    """Identify a native reply destination without using a per-message handle."""
    # A thread owns many per-message handles. A handle outside a thread
    # cannot address the thread, even when the platform reuses its ID.
    thread = metadata.get("thread_id")
    return (
        metadata.get("conversation_id") or None,
        metadata.get("is_group"),
        thread or None,
        None if thread else metadata.get("sdk_reply_to") or None,
    )


class InputSource(BaseModel):
    """Origin assigned by the receiving adapter after access checks."""

    model_config = ConfigDict(frozen=True)
    channel: str
    actor: str
    sender: str
    conversation: str
    event_ids: tuple[str, ...] = ()
    generation: str | None = None
    account: str | None = None
    session_user: str | None = None

    @property
    def channel_principal(self):
        """Authenticated author within a channel instance."""
        return (
            self.channel,
            self.account,
            self.generation,
            self.actor,
            self.sender,
        )

    def delivery_key(self, session_id, kind, identity, payload_kind="user"):
        return (
            session_id,
            self.channel,
            self.account,
            self.actor,
            self.sender,
            self.conversation,
            payload_kind,
            kind,
            identity,
        )


class InputRoute(BaseModel):
    """Reconstructible native addressing, scoped to the admitted generation."""

    fields: dict[str, str | bool | int] = Field(default_factory=dict)
    requires_live_request: bool = False

    @property
    def scope(self):
        return reply_scope(self.fields)

    @property
    def is_private(self) -> bool:
        """An unknown type or shared session never grants a private scope."""
        return (
            self.fields.get("is_group") is False
            and not self.shares_session_between_senders
        )

    @property
    def shares_session_between_senders(self) -> bool:
        return self.fields.get("_sdk_session_scope") == "group"

    @classmethod
    def from_metadata(cls, metadata):
        # These scalar fields have transport-defined addressing or ACL meaning.
        # All other delivery state stays with the admitting adapter.
        stable = {
            "is_group",
            "bot_mentioned",
            "sdk_reply_to",
            "thread_id",
            "reply_to_message_id",
            "conversation_id",
            "conversation_type",
            "_sdk_session_scope",
            "_sdk_private_reply",
            "_sdk_channel_instance",
            "message_id",
        }
        fields = {
            key: value
            for key, value in metadata.items()
            if key in stable and type(value) in (str, bool, int)
        }
        derived = {
            "_sdk_sender_id",
            "_sdk_acl_sender_id",
            "_sdk_message_ids",
            "_sdk_event_ids",
        }
        return cls(
            fields=fields,
            requires_live_request=any(
                key not in fields and key not in derived and value is not None
                for key, value in metadata.items()
            ),
        )


class UserInput(BaseModel):
    kind: Literal["user"] = "user"
    messages: tuple[Message, ...]


class ExternalNotice(BaseModel):
    kind: Literal["notice"] = "notice"
    topic: str
    data: JsonValue

    def render(self, source: InputSource) -> str:
        """Present the notice to the model without its routing envelope."""
        origin = source.actor
        if source.sender and source.sender not in (source.actor, self.topic):
            origin = f"{source.sender} via {origin}"
        body = self.data
        if isinstance(body, dict) and isinstance(body.get("text"), str):
            body = body["text"]
        if not isinstance(body, str):
            body = yaml.safe_dump(
                body,
                allow_unicode=True,
                sort_keys=False,
            ).rstrip()
        if source.channel == "subscription" and source.account:
            origin += f" · subscription {source.account}"
        heading = f"[{self.topic} from {origin}]"
        return f"{heading}\n{body}"


class SessionInput(BaseModel):
    """Serializable delivery addressed to a host chat across run lifetimes."""

    model_config = ConfigDict(extra="forbid")
    _submission_digest: str | None = PrivateAttr(default=None)
    input_id: str = Field(default_factory=lambda: uuid4().hex)
    session_id: str
    received_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
    )
    source: InputSource
    route: InputRoute = Field(default_factory=InputRoute)
    payload: UserInput | ExternalNotice = Field(
        discriminator="kind",
    )
    intent: Literal["auto", "steer", "follow_up", "interrupt", "stop"] = "auto"
    expected_run_id: str | None = None
    submitted_during_run_id: str | None = None
    correlation_id: str | None = None

    @property
    def requires_active_run(self) -> bool:
        """An explicit steer or run target cannot become a later turn."""
        return self.intent in ("steer", "stop") or bool(self.expected_run_id)

    @property
    def delivery_keys(self):
        source = self.source
        if source.event_ids:
            # A resent Stop has the same origin even if its addressed chat
            # was created or deleted after the first attempt.
            address = self.session_id
            kind = "event"
            if self.intent == "stop":
                address = source.conversation
                kind = "stop_event"
            return tuple(
                source.delivery_key(
                    address,
                    kind,
                    event_id,
                    self.payload.kind,
                )
                for event_id in set(source.event_ids)
            )
        return (
            source.delivery_key(
                self.session_id,
                "input",
                self.input_id,
                self.payload.kind,
            ),
        )

    @classmethod
    def for_notice(
        cls,
        chat_id: str,
        source: InputSource,
        notice: ExternalNotice,
    ):
        """Bind an event retry to its original content within the source scope."""
        envelope = cls(session_id=chat_id, source=source, payload=notice)
        envelope._submission_digest = hashlib.sha256(
            notice.model_dump_json().encode(),
        ).hexdigest()
        return envelope

    @classmethod
    def from_request(
        cls,
        chat_id: str,
        request: AgentRequest,
        submission_digest: str | None = None,
    ) -> SessionInput:
        """Snapshot the authored input after the transport admits its sender."""
        meta = getattr(request, "channel_meta", None) or {}
        event_ids = (
            meta.get("_sdk_event_ids") or meta.get("_sdk_message_ids") or ()
        )
        if not event_ids and meta.get("message_id"):
            event_ids = (meta["message_id"],)
        envelope = cls(
            session_id=chat_id,
            route=InputRoute.from_metadata(meta),
            source=InputSource(
                channel=request.channel,
                actor=getattr(request, "acl_sender_id", "")
                or meta.get("_sdk_acl_sender_id")
                or request.user_id
                or "",
                sender=meta.get("_sdk_sender_id") or request.user_id or "",
                conversation=request.session_id or "",
                event_ids=tuple(str(value) for value in event_ids),
                session_user=request.user_id,
                generation=meta.get("_sdk_channel_instance"),
            ),
            payload=UserInput(messages=tuple(request.input)),
        )
        envelope._submission_digest = submission_digest
        return envelope


class InputReceipt(BaseModel):
    """Admission and subsequent consumption are independently observable."""

    session_id: str
    input_id: str
    _submission_digest: str | None = PrivateAttr(default=None)
    run_id: str | None = Field(
        default=None,
        description="Run assigned at admission or by Send now.",
    )
    sequence: int | None = None
    queue_number: int | None = None
    disposition: Literal[
        "started",
        "steer_accepted",
        "interrupt_accepted",
        "stopped",
        "followup_queued",
        "recorded",
        "accepted_pending",
        "rejected",
    ]
    status: Literal[
        "pending",
        "claimed",
        "paused",
        "applied",
        "completed",
        "unconsumed",
        "failed",
        "cancelled",
        "withdrawn",
        "deleted",
    ] = "pending"
    reason: str | None = None

    @property
    def awaiting_execution(self) -> bool:
        """Keep a queue slot until an admitted input is consumed or released."""
        return self.status in ("pending", "claimed")

    @classmethod
    def for_input(cls, envelope, reason=None):
        receipt = cls(
            session_id=envelope.session_id,
            input_id=envelope.input_id,
            disposition="rejected",
            status="failed",
            reason=reason,
        )
        receipt._submission_digest = envelope._submission_digest
        return receipt

    def matches(self, envelope: SessionInput) -> bool:
        """Check the full submission for sources that bind retries to content."""
        digest = envelope._submission_digest
        return digest is None or self._submission_digest == digest
