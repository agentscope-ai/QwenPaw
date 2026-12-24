# -*- coding: utf-8 -*-
"""Community connection and inbox sync using the shared Platform session.

Local QwenPaw reuses the Console Platform account login, hosted QwenPaw
receives a CLI-family token from the Platform hosted bridge, and the
standalone PKCE/password login remains as a fallback.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable, Sequence
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from . import community_store as store
from . import community_credentials as credentials
from ..utils.io_utils import run_sync_io

PLATFORM = "https://platform.agentscope.io"
PLATFORM_MANAGED_SOURCES = frozenset({"platform", "platform_hosted"})
AUTH_TTL = 300
PAGE_SIZE = 50
PAGES_PER_SYNC = 5


def normalize_platform_url(value: str | None) -> str:
    """Only the production Platform origin is accepted."""
    if not isinstance(value, str) or value != PLATFORM:
        raise CommunityConnectionError("invalid_platform_url", 400)
    return PLATFORM


class CommunityConnectionError(Exception):
    """A sanitized error code suitable for the local settings UI."""

    def __init__(
        self,
        code: str,
        status_code: int = 400,
        retry_after: float | None = None,
    ):
        self.code = code
        self.status_code = status_code
        self.retry_after = retry_after
        super().__init__(code)


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """Parse Retry-After (delta-seconds or HTTP-date) into seconds."""
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, when.timestamp() - time.time())


@dataclass(frozen=True)
class ConnectionConfig:
    """Platform client defaults with explicit operator overrides."""

    client_id: str = ""
    scopes: str = ""
    messages_enabled: bool = True
    interval: float = 120

    @classmethod
    def from_environment(cls) -> "ConnectionConfig":
        try:
            interval = float(os.getenv("QWENPAW_COMMUNITY_INTERVAL", "120"))
        except ValueError:
            interval = 120.0
        if interval <= 0:
            interval = 120.0
        return cls(
            client_id=os.getenv(
                "QWENPAW_COMMUNITY_CLIENT_ID",
                "agentscope-platform-cli",
            ).strip(),
            scopes=os.getenv(
                "QWENPAW_COMMUNITY_SCOPES",
                "platform:control",
            ).strip(),
            messages_enabled=os.getenv(
                "QWENPAW_COMMUNITY_MESSAGES_ENABLED",
                "true",
            ).lower()
            in {"true", "1", "yes"},
            interval=interval,
        )

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.scopes)


def safe_platform_link(
    value: Any,
    *,
    platform_url: str = PLATFORM,
) -> str | None:
    """Permit only HTTPS Platform destinations in untrusted notifications."""
    if not isinstance(value, str) or len(value) > 4096:
        return None
    if any(ord(char) < 32 for char in value) or "\\" in value:
        return None
    try:
        base = normalize_platform_url(platform_url)
    except CommunityConnectionError:
        base = PLATFORM
    url = (
        base + value
        if value.startswith("/") and not value.startswith("//")
        else value
    )
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != "platform.agentscope.io"
    ):
        return None
    return url


def safe_avatar_url(value: Any) -> str | None:
    """Permit an HTTPS avatar URL (Platform or OSS) from the trusted /me.

    Unlike ``safe_platform_link`` this does not pin the host: account
    avatars are served from OSS. The value comes from the user's own
    token-authenticated profile and is only rendered as an image source,
    so any credential-free HTTPS URL is acceptable.
    """
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or re.search(r'[\s<>"()]', value)
    ):
        return None
    return value


def _timestamp(value: Any) -> float:
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        return datetime.fromisoformat(
            str(value).replace("Z", "+00:00"),
        ).timestamp()
    except (TypeError, ValueError, OverflowError):
        return time.time()


def normalize_message(
    kind: str,
    item: dict,
    *,
    initial: bool,
    platform_url: str = PLATFORM,
) -> dict | None:
    """Convert Platform My Messages feeds to local inbox events."""
    if kind in ("interactions", "feedback", "notifications"):
        return normalize_platform_message(
            kind,
            item,
            initial=initial,
            platform_url=platform_url,
        )
    is_reply = kind == "comments"
    remote_id = item.get("reply_id" if is_reply else "mention_id")
    if (
        not isinstance(remote_id, (str, int))
        or isinstance(remote_id, bool)
        or not str(remote_id)
    ):
        return None
    title = item.get("resource_name" if is_reply else "source_title") or (
        "Community reply" if is_reply else "Community mention"
    )
    body = item.get("reply_content" if is_reply else "source_summary") or ""
    url = item.get("resource_link" if is_reply else "source_link")
    if not url and not is_reply:
        url = item.get("mentioned_resource_link")
    event_type = "reply" if is_reply else "mention"
    if (
        is_reply
        and item.get("event_type") == "comment_on_my_resource"
        and item.get("resource_type") in ("plugin", "app", "skill")
    ):
        event_type = "resource_feedback"
    elif (
        not is_reply
        and item.get("event_type") == "mention_my_resource"
        and item.get("source_type") == "community"
        and item.get("content_type") == "question"
        and item.get("mentioned_resource_type") in ("plugin", "skill")
    ):
        event_type = "resource_feedback"
    return {
        "remote_id": f"{kind}:{remote_id}",
        "event_type": event_type,
        "title": str(title)[:300],
        "body": str(body)[:8000],
        "created_at": _timestamp(
            item.get("created_at") or item.get("occurred_at"),
        ),
        "read": (
            not bool(item["has_unread"]) if "has_unread" in item else initial
        ),
        "payload": {
            "discussion_url": safe_platform_link(
                url,
                platform_url=platform_url,
            ),
            "received_at": time.time(),
            "resource_name": str(
                item.get(
                    "resource_name" if is_reply else "mentioned_resource_name",
                )
                or "",
            )[:300],
            "resource_type": item.get(
                "resource_type" if is_reply else "mentioned_resource_type",
            ),
            "resource_id": item.get(
                "resource_id" if is_reply else "mentioned_resource_id",
            ),
            "sender": {
                "name": str(
                    item.get(
                        (
                            "replier_display_name"
                            if is_reply
                            else "actor_display_name"
                        ),
                    )
                    or "",
                )[:200],
                "avatar_url": safe_platform_link(
                    item.get(
                        (
                            "replier_avatar_url"
                            if is_reply
                            else "actor_avatar_url"
                        ),
                    ),
                    platform_url=platform_url,
                ),
            },
        },
    }


def normalize_platform_message(
    kind: str,
    item: dict,
    *,
    initial: bool,
    platform_url: str = PLATFORM,
) -> dict | None:
    """Map remaining My Messages tabs without changing remote read state."""
    id_key = {
        "interactions": "interaction_id",
        "feedback": "id",
        "notifications": "notification_id",
    }[kind]
    remote_id = item.get(id_key)
    if (
        not isinstance(remote_id, (str, int))
        or isinstance(remote_id, bool)
        or not str(remote_id)
    ):
        return None
    occurred = item.get("created_at")
    if kind == "interactions":
        title = (
            (item.get("action_type_label") or item.get("action_type") or "")
            + " "
            + (item.get("target_title") or "")
        )
        body = item.get("target_summary")
        url = item.get("target_link") or item.get("parent_link")
        occurred = item.get("occurred_at")
    elif kind == "feedback":
        title = item.get("description_preview") or item.get("description")
        body = item.get("last_comment_preview") or item.get("description")
        url = normalize_platform_url(platform_url) + "/notifications"
        occurred = (
            item.get("last_comment_at") or item.get("updated_at") or occurred
        )
        # A ticket can receive further replies under the same ticket ID.
        remote_id = f"{remote_id}:{occurred}"
    else:
        title, body, url = (
            item.get("title"),
            item.get("content"),
            item.get("link_url"),
        )
    return {
        "remote_id": f"{kind}:{remote_id}",
        "event_type": {
            "interactions": "interaction",
            "feedback": "platform_feedback",
            "notifications": "notification",
        }[kind],
        "title": str(title or "Platform message")[:300],
        "body": str(body or "")[:8000],
        "created_at": _timestamp(occurred),
        "read": (
            not bool(item["has_unread"]) if "has_unread" in item else initial
        ),
        "payload": {
            "discussion_url": safe_platform_link(
                url,
                platform_url=platform_url,
            ),
            "received_at": time.time(),
            "platform_tab": kind,
            "resource_name": str(item.get("target_title") or "")[:300],
            "resource_type": item.get("target_type"),
            "resource_id": item.get("target_id"),
            "sender": {
                "name": str(
                    item.get("actor_display_name")
                    or item.get("last_comment_author_role_label")
                    or "AgentScope Platform",
                )[:200],
            },
        },
    }


def _page_events(
    kind: str,
    items: list,
    *,
    initial: bool,
    head: str | None,
    checkpoint: str | None,
    platform_url: str = PLATFORM,
) -> tuple[list[dict], str | None, bool]:
    """Normalize one page up to the previously persisted remote event."""
    events = []
    for item in items:
        if not isinstance(item, dict):
            continue
        event = normalize_message(
            kind,
            item,
            initial=initial,
            platform_url=platform_url,
        )
        if event is None:
            continue
        head = head or event["remote_id"]
        if event["remote_id"] == checkpoint:
            return events, head, True
        events.append(event)
    return events, head, False


_ACTIVE_SERVICE: "CommunityConnectionService | None" = None


def current_service() -> "CommunityConnectionService | None":
    return _ACTIVE_SERVICE


_SESSION_FIELDS = ("access_token", "refresh_token", "expires_at")


def _platform_metadata(connection: dict, *, source: str) -> dict:
    metadata = {
        key: value
        for key, value in connection.items()
        if key not in _SESSION_FIELDS and key != "password_account"
    }
    metadata["source"] = source
    return metadata


@dataclass(frozen=True)
class PlatformSnapshot:
    status: str
    session: Any | None = None
    platform_url: str | None = None


@dataclass
class ResolvedConnection:
    connection: dict | None = None
    access_token: str | None = None
    expires_at: float | None = None
    unavailable: bool = False
    signed_out: bool = False
    error: str | None = None


class CommunityConnectionService:
    """Own one runtime's ephemeral authorization and durable connection."""

    def __init__(
        self,
        config: ConnectionConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        platform_session_provider: (
            Callable[..., Awaitable[tuple[Any, str] | None]] | None
        ) = None,
    ) -> None:
        self.config = config or ConnectionConfig.from_environment()
        self._transport = transport
        self._platform_session_provider = platform_session_provider
        self._provider_accepts_force_refresh = True
        if platform_session_provider is not None:
            try:
                parameters = inspect.signature(
                    platform_session_provider,
                ).parameters
                self._provider_accepts_force_refresh = (
                    "force_refresh" in parameters
                    or any(
                        parameter.kind == inspect.Parameter.VAR_KEYWORD
                        for parameter in parameters.values()
                    )
                )
            except (TypeError, ValueError):
                pass
        self._default_platform_url = PLATFORM
        self._lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._sync_lock = asyncio.Lock()
        self._flow: dict | None = None
        self._server: asyncio.Server | None = None
        self._expiry_task: asyncio.Task | None = None
        self._closed = asyncio.Event()
        self._credential_revision = 0
        global _ACTIVE_SERVICE
        _ACTIVE_SERVICE = self

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        platform_url: str | None = None,
        **kwargs,
    ) -> dict:
        # Keep user-controlled identifiers confined to the path: base_url
        # alone would still allow an absolute URL to override the host.
        if (
            not path.startswith("/api/")
            or any(ord(char) < 32 or ord(char) == 127 for char in path)
            or any(char in path for char in "\\?#")
        ):
            raise CommunityConnectionError("invalid_platform_path")
        base = normalize_platform_url(
            platform_url or self._default_platform_url,
        )
        host = urlsplit(base).hostname
        url = httpx.URL(
            scheme="https",
            host=host,
            path=path,
        )
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with httpx.AsyncClient(
                base_url=base,
                timeout=15,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = await client.request(
                    method,
                    url,
                    headers=headers,
                    **kwargs,
                )
            if path == "/api/cli/v1/auth/login" and response.status_code in {
                400,
                401,
                403,
            }:
                raise CommunityConnectionError("credentials_rejected", 409)
            if response.status_code == 401:
                raise CommunityConnectionError("authorization_expired", 401)
            if response.status_code == 403:
                raise CommunityConnectionError("permission_not_granted", 403)
            if response.status_code == 429:
                raise CommunityConnectionError(
                    "rate_limited",
                    429,
                    retry_after=_retry_after_seconds(response),
                )
            if not response.is_success:
                raise CommunityConnectionError("platform_unavailable", 502)
            if method == "DELETE" and response.status_code == 204:
                return {"data": {}}
            data = response.json()
            if not isinstance(data, dict) or data.get("success") is False:
                raise CommunityConnectionError(
                    "invalid_platform_response",
                    502,
                )
            if method == "DELETE" and "data" in data and data["data"] is None:
                data["data"] = {}
            return data
        except httpx.RequestError as exc:
            raise CommunityConnectionError("network_unavailable", 502) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise CommunityConnectionError(
                "invalid_platform_response",
                502,
            ) from exc

    async def _platform_snapshot(
        self,
        *,
        force_refresh: bool = False,
    ) -> PlatformSnapshot:
        if self._platform_session_provider is None:
            return PlatformSnapshot("unavailable")
        try:
            if self._provider_accepts_force_refresh:
                value = await self._platform_session_provider(
                    force_refresh=force_refresh,
                )
            else:
                value = await self._platform_session_provider()
        except Exception:
            return PlatformSnapshot("unavailable")
        if value is None:
            return PlatformSnapshot("signed_out")
        try:
            session, raw_url = value
            account_id = session.user_id
            access_token = session.access_token
            if (
                not isinstance(account_id, (str, int))
                or isinstance(account_id, bool)
                or not str(account_id)
                or not isinstance(access_token, str)
                or not access_token
            ):
                return PlatformSnapshot("unavailable")
            platform_url = normalize_platform_url(raw_url)
        except (
            AttributeError,
            TypeError,
            ValueError,
            CommunityConnectionError,
        ):
            return PlatformSnapshot("unavailable")
        return PlatformSnapshot("active", session, platform_url)

    async def _bind_platform_snapshot(
        self,
        snapshot: PlatformSnapshot,
        revision: int,
    ) -> dict | None:
        session = snapshot.session
        platform_url = normalize_platform_url(snapshot.platform_url)
        account_id = str(session.user_id)
        async with self._lock:
            current = await store.get_connection()
            if revision != self._credential_revision:
                return current
            if (
                current
                and current.get("source") == "platform"
                and current.get("account_id") == account_id
                and current.get("platform_url") == platform_url
            ):
                return current
            same_account = bool(
                current and current.get("account_id") == account_id,
            )
            display_name = str(
                getattr(session, "display_name", "")
                or (
                    current.get("display_name")
                    if same_account and current
                    else ""
                )
                or account_id,
            )[:200]
            connection = {
                "account_id": account_id,
                "display_name": display_name,
                "avatar_url": current.get("avatar_url")
                if same_account and current
                else None,
                "sync_enabled": (current or {}).get(
                    "sync_enabled",
                    self.config.messages_enabled,
                ),
                "message_types": (current or {}).get(
                    "message_types",
                    store.MESSAGE_TYPES,
                ),
                "connection_id": (
                    current.get("connection_id")
                    if same_account
                    and current
                    and current.get("connection_id")
                    else str(uuid.uuid4())
                ),
                "platform_url": platform_url,
                "source": "platform",
            }
            await store.save_connection(
                connection,
                authorization_completed=True,
            )
            self._credential_revision += 1
            return connection

    async def _clear_confirmed_platform_logout(self, revision: int) -> str:
        async with self._lock:
            current = await store.get_connection()
            if not current or current.get("source") != "platform":
                return "none"
            if revision != self._credential_revision:
                return "stale"
            await store.disconnect()
            try:
                await run_sync_io(credentials.clear_platform_session)
            except (OSError, ValueError):
                pass
            self._credential_revision += 1
            await self._stop_flow("cancelled")
            return "cleared"

    async def _hosted_connection(
        self,
        connection: dict,
        *,
        force_refresh: bool,
        require_token: bool,
    ) -> ResolvedConnection:
        session_data = await run_sync_io(credentials.load_platform_session)
        try:
            platform_url = normalize_platform_url(
                connection.get("platform_url"),
            )
        except CommunityConnectionError:
            return ResolvedConnection(
                connection,
                unavailable=True,
                error="authorization_expired",
            )
        if (
            not session_data
            or session_data.get("account_id") != connection.get("account_id")
            or session_data.get("platform_url") != platform_url
        ):
            return ResolvedConnection(
                connection,
                unavailable=True,
                error="authorization_expired",
            )
        expires_at = float(session_data["expires_at"])
        if require_token and (force_refresh or expires_at <= time.time() + 60):
            try:
                tokens = await self._request(
                    "POST",
                    "/api/cli/v1/auth/refresh",
                    json={"refresh_token": session_data["refresh_token"]},
                    platform_url=platform_url,
                )
                refreshed = await self._connection_from_tokens(
                    tokens,
                    connection,
                    platform_url=platform_url,
                )
                refreshed["source"] = "platform_hosted"
                refreshed_expires = refreshed.get("expires_at")
                if not isinstance(
                    refreshed_expires,
                    (int, float),
                ) or isinstance(refreshed_expires, bool):
                    refreshed_expires = time.time()
                metadata = _platform_metadata(
                    refreshed,
                    source="platform_hosted",
                )
                session_payload = {
                    "account_id": metadata["account_id"],
                    "platform_url": platform_url,
                    "access_token": refreshed["access_token"],
                    "refresh_token": refreshed.get("refresh_token")
                    or session_data["refresh_token"],
                    "expires_at": float(refreshed_expires),
                }
                async with self._lock:
                    current = await store.get_connection()
                    if (
                        not current
                        or current.get("connection_id")
                        != connection["connection_id"]
                        or current.get("account_id")
                        != connection["account_id"]
                        or current.get("source") != "platform_hosted"
                    ):
                        raise CommunityConnectionError(
                            "connection_changed",
                            409,
                        )
                    metadata["connection_id"] = current["connection_id"]
                    metadata["sync_enabled"] = current.get(
                        "sync_enabled",
                        False,
                    )
                    metadata["message_types"] = current.get(
                        "message_types",
                        store.MESSAGE_TYPES,
                    )
                    await run_sync_io(
                        credentials.save_platform_session,
                        session_payload,
                    )
                    saved = await store.save_connection(
                        metadata,
                        expected_account_id=connection["account_id"],
                        expected_connection_id=connection["connection_id"],
                    )
                    if not saved:
                        raise CommunityConnectionError(
                            "connection_changed",
                            409,
                        )
                return ResolvedConnection(
                    metadata,
                    access_token=refreshed["access_token"],
                    expires_at=float(refreshed_expires),
                )
            except CommunityConnectionError as exc:
                if exc.code == "connection_changed":
                    raise
                if exc.code == "authorization_expired":
                    return ResolvedConnection(
                        connection,
                        unavailable=True,
                        error="authorization_expired",
                    )
                if exc.code == "account_changed":
                    return ResolvedConnection(
                        connection,
                        unavailable=True,
                        error="connection_changed",
                    )
                return ResolvedConnection(
                    connection,
                    unavailable=True,
                    error="platform_unavailable",
                )
        return ResolvedConnection(
            connection,
            access_token=session_data["access_token"],
            expires_at=expires_at,
        )

    async def _standalone_connection(
        self,
        connection: dict,
        *,
        force_refresh: bool,
        require_token: bool,
    ) -> ResolvedConnection:
        if not require_token:
            return ResolvedConnection(
                connection,
                access_token=connection.get("access_token"),
                expires_at=connection.get("expires_at"),
            )
        expires = connection.get("expires_at")
        if not force_refresh and (not expires or expires > time.time() + 60):
            token = connection.get("access_token")
            if not token:
                return ResolvedConnection(
                    connection,
                    unavailable=True,
                    error="authorization_expired",
                )
            return ResolvedConnection(
                connection,
                access_token=token,
                expires_at=expires,
            )
        try:
            if not connection.get("refresh_token"):
                raise CommunityConnectionError("authorization_expired", 401)
            base = normalize_platform_url(
                connection.get("platform_url", self._default_platform_url),
            )
            tokens = await self._request(
                "POST",
                "/api/cli/v1/auth/refresh",
                json={"refresh_token": connection["refresh_token"]},
                platform_url=base,
            )
            refreshed = await self._connection_from_tokens(
                tokens,
                connection,
                platform_url=base,
            )
            if connection.get("password_account"):
                refreshed["password_account"] = connection["password_account"]
        except CommunityConnectionError as exc:
            if exc.code != "authorization_expired":
                raise
            renewed = await self._password_reconnect(connection)
            if renewed is None:
                raise
            return ResolvedConnection(
                renewed,
                access_token=renewed.get("access_token"),
                expires_at=renewed.get("expires_at"),
            )
        async with self._lock:
            current = await store.get_connection()
            if (
                not current
                or current.get("connection_id") != connection["connection_id"]
            ):
                raise CommunityConnectionError("connection_changed", 409)
            refreshed["sync_enabled"] = current.get("sync_enabled", False)
            refreshed["message_types"] = current.get(
                "message_types",
                store.MESSAGE_TYPES,
            )
            saved = await store.save_connection(
                refreshed,
                expected_account_id=connection["account_id"],
                expected_connection_id=connection["connection_id"],
            )
            if not saved:
                raise CommunityConnectionError("connection_changed", 409)
        return ResolvedConnection(
            refreshed,
            access_token=refreshed.get("access_token"),
            expires_at=refreshed.get("expires_at"),
        )

    async def _resolve_connection(
        self,
        *,
        force_refresh: bool = False,
        expected_connection_id: str | None = None,
        require_token: bool = True,
    ) -> ResolvedConnection:
        stored = await store.get_connection()
        if (
            stored
            and expected_connection_id
            and stored.get("connection_id") != expected_connection_id
        ):
            raise CommunityConnectionError("connection_changed", 409)
        source = stored.get("source") if stored else None
        if self._platform_session_provider is not None and source in (
            None,
            "platform",
        ):
            revision = self._credential_revision
            snapshot = await self._platform_snapshot(
                force_refresh=force_refresh,
            )
            if snapshot.status == "active":
                if (
                    stored is not None
                    and source == "platform"
                    and stored.get("account_id")
                    != str(snapshot.session.user_id)
                ):
                    return ResolvedConnection(
                        stored,
                        unavailable=require_token,
                        error="connection_changed",
                    )
                bound = await self._bind_platform_snapshot(
                    snapshot,
                    revision,
                )
                if bound is None:
                    return ResolvedConnection(error="connection_changed")
                if (
                    str(snapshot.session.user_id) != bound.get("account_id")
                    or snapshot.platform_url != bound.get("platform_url")
                    or bound.get("source") != "platform"
                ):
                    return ResolvedConnection(
                        bound,
                        unavailable=require_token,
                        error="connection_changed",
                    )
                if (
                    expected_connection_id
                    and bound.get("connection_id") != expected_connection_id
                ):
                    raise CommunityConnectionError("connection_changed", 409)
                return ResolvedConnection(
                    bound,
                    access_token=snapshot.session.access_token,
                    expires_at=snapshot.session.expires_at,
                )
            if snapshot.status == "signed_out":
                outcome = await self._clear_confirmed_platform_logout(
                    revision,
                )
                if stored is not None and source == "platform":
                    if outcome == "stale":
                        current = await store.get_connection()
                        if current and current.get("source") == "platform":
                            return ResolvedConnection(
                                current,
                                unavailable=require_token,
                                error="connection_changed",
                            )
                    return ResolvedConnection(signed_out=True)
            elif stored is not None and source == "platform":
                return ResolvedConnection(
                    stored,
                    unavailable=True,
                    error="platform_unavailable",
                )
        current = await store.get_connection()
        if (
            current
            and expected_connection_id
            and current.get("connection_id") != expected_connection_id
        ):
            raise CommunityConnectionError("connection_changed", 409)
        if current is None:
            return ResolvedConnection()
        source = current.get("source")
        if source == "platform":
            return ResolvedConnection(
                current,
                unavailable=True,
                error="platform_unavailable",
            )
        if source == "platform_hosted":
            return await self._hosted_connection(
                current,
                force_refresh=force_refresh,
                require_token=require_token,
            )
        return await self._standalone_connection(
            current,
            force_refresh=force_refresh,
            require_token=require_token,
        )

    async def connect_platform_session(
        self,
        *,
        access_token: str,
        refresh_token: str,
        expires_in: int,
        platform_url: str,
    ) -> dict:
        base = normalize_platform_url(platform_url)
        if (
            not isinstance(access_token, str)
            or not access_token
            or len(access_token) > 8192
            or not isinstance(refresh_token, str)
            or not refresh_token
            or len(refresh_token) > 8192
            or isinstance(expires_in, bool)
            or not isinstance(expires_in, int)
            or expires_in < 0
            or expires_in > 90 * 86400
        ):
            raise CommunityConnectionError("platform_session_required", 422)
        tokens = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_in": expires_in,
            "token_type": "Bearer",
        }
        async with self._lock:
            self._credential_revision += 1
            revision = self._credential_revision
            await self._stop_flow("cancelled")
        connection = await self._connection_from_tokens(
            tokens,
            platform_url=base,
        )
        connection["source"] = "platform_hosted"
        metadata = _platform_metadata(connection, source="platform_hosted")
        session_payload = {
            "account_id": connection["account_id"],
            "platform_url": base,
            "access_token": access_token,
            "refresh_token": connection.get("refresh_token") or refresh_token,
            "expires_at": time.time() + expires_in,
        }
        async with self._lock:
            current = await store.get_connection()
            if revision != self._credential_revision or self._closed.is_set():
                if (
                    current
                    and current.get("source") == "platform_hosted"
                    and current.get("account_id") == connection["account_id"]
                    and current.get("platform_url") == base
                ):
                    merged = current
                    saved = await run_sync_io(credentials.load)
                    if saved["password"]:
                        await run_sync_io(credentials.pause)
                    return {
                        "connected": True,
                        "account": {
                            "id": merged["account_id"],
                            "display_name": merged.get("display_name"),
                            "avatar_url": merged.get("avatar_url"),
                        },
                        "managed_by_platform": True,
                    }
                raise CommunityConnectionError("connection_changed", 409)
            if (
                current
                and current.get("account_id") == connection["account_id"]
            ):
                metadata["connection_id"] = current.get(
                    "connection_id",
                    metadata["connection_id"],
                )
            await run_sync_io(
                credentials.save_platform_session,
                session_payload,
            )
            saved_connection = await store.save_connection(
                metadata,
                authorization_completed=True,
            )
            if not saved_connection:
                raise CommunityConnectionError("connection_changed", 409)
            self._credential_revision += 1
            saved = await run_sync_io(credentials.load)
            if saved["password"]:
                await run_sync_io(credentials.pause)
        return {
            "connected": True,
            "account": {
                "id": metadata["account_id"],
                "display_name": metadata.get("display_name"),
                "avatar_url": metadata.get("avatar_url"),
            },
            "managed_by_platform": True,
        }

    async def status(
        self,
        *,
        local: bool,
    ) -> dict:
        resolved_error = None
        try:
            resolved = await self._resolve_connection(require_token=False)
            connection = resolved.connection
            unavailable = resolved.unavailable
            resolved_error = resolved.error
        except CommunityConnectionError:
            connection = await store.get_connection()
            unavailable = False
        sync = await store.get_sync_state()
        reason = "not_configured" if not self.config.configured else None
        pending = self._flow and self._flow["status"] in {
            "pending",
            "exchanging",
        }
        status = (
            "connected" if connection and not unavailable else "disconnected"
        )
        if not connection:
            status = reason or ("authorizing" if pending else "disconnected")
        elif unavailable or sync.get("last_error") == "authorization_expired":
            status = "expired"
        credential_status = {}
        if self.config.configured:
            saved = await run_sync_io(credentials.load)
            credential_status = {
                "saved_account": saved["account"],
                "password_saved": bool(saved["password"]),
                "credential_state": saved["state"],
            }
        return {
            **credential_status,
            "password_login_supported": self.config.configured,
            "status": status,
            "configured": self.config.configured,
            "connected": connection is not None,
            "managed_by_platform": bool(
                connection
                and connection.get("source") in PLATFORM_MANAGED_SOURCES,
            ),
            "platform_url": connection.get("platform_url")
            if connection
            else None,
            "local_login_supported": local and self.config.configured,
            "connection_available": reason is None,
            "unavailable_reason": reason,
            "messages_enabled": self.config.configured
            and self.config.messages_enabled,
            "messages_available": self.config.configured
            and self.config.messages_enabled,
            "messages_unavailable_reason": (
                None
                if self.config.messages_enabled
                else "messages_not_configured"
            ),
            "supported_notifications": [
                "replies",
                "mentions",
                "resource_comments",
                "resource_questions",
                "interactions",
                "feedback",
                "notifications",
            ],
            "account": (
                {
                    "id": connection["account_id"],
                    "display_name": connection.get("display_name"),
                    "avatar_url": connection.get("avatar_url"),
                }
                if connection
                else None
            ),
            "sync_enabled": bool(
                connection and connection.get("sync_enabled"),
            ),
            "message_types": (connection or {}).get(
                "message_types",
                store.MESSAGE_TYPES,
            ),
            "last_success_at": sync.get("last_success_at"),
            "last_error": (
                resolved_error
                if unavailable and resolved_error
                else sync.get("last_error")
            ),
            "authorization": (
                {
                    key: self._flow.get(key)
                    for key in ("flow_id", "authorize_url", "expires_at")
                }
                if pending
                else None
            ),
        }

    async def start(self, *, local: bool) -> dict:
        if not self.config.configured:
            raise CommunityConnectionError("not_configured", 409)
        if not local:
            raise CommunityConnectionError("unsupported_remote", 409)
        async with self._lock:
            self._credential_revision += 1
            await self._stop_flow("cancelled")
            self._closed.clear()
            state, verifier, flow_id = (
                secrets.token_urlsafe(32),
                secrets.token_urlsafe(48),
                secrets.token_urlsafe(24),
            )
            self._server = await asyncio.start_server(
                self._callback,
                "127.0.0.1",
                0,
                limit=8192,
            )
            port = self._server.sockets[0].getsockname()[1]
            callback_path = f"/callback/{secrets.token_urlsafe(24)}"
            redirect_uri = f"http://127.0.0.1:{port}{callback_path}"
            challenge = (
                base64.urlsafe_b64encode(
                    hashlib.sha256(verifier.encode()).digest(),
                )
                .decode()
                .rstrip("=")
            )
            self._flow = {
                "flow_id": flow_id,
                "state": state,
                "verifier": verifier,
                "redirect_uri": redirect_uri,
                "callback_path": callback_path,
                "status": "pending",
                "expires_at": time.time() + AUTH_TTL,
            }
            self._expiry_task = asyncio.create_task(self._expire(flow_id))
            authorize_url = (
                self._default_platform_url
                + "/cli/login?"
                + urlencode(
                    {
                        "client_id": self.config.client_id,
                        "source": "qwenpaw-community",
                        "response_type": "code",
                        "redirect_uri": redirect_uri,
                        "scope": self.config.scopes,
                        "state": state,
                        "code_challenge": challenge,
                        "code_challenge_method": "S256",
                    },
                )
            )
            self._flow["authorize_url"] = authorize_url
            return {
                "flow_id": flow_id,
                "authorize_url": authorize_url,
                "expires_at": self._flow["expires_at"],
            }

    async def authorization_status(self, flow_id: str) -> dict:
        async with self._lock:
            if not self._flow or not secrets.compare_digest(
                self._flow["flow_id"],
                flow_id,
            ):
                raise CommunityConnectionError("authorization_not_found", 404)
            return {
                key: self._flow.get(key)
                for key in ("flow_id", "status", "error", "expires_at")
            }

    async def cancel(self, flow_id: str) -> None:
        async with self._lock:
            if not self._flow or not secrets.compare_digest(
                self._flow["flow_id"],
                flow_id,
            ):
                raise CommunityConnectionError("authorization_not_found", 404)
            await self._stop_flow("cancelled")

    async def _stop_flow(self, status: str) -> None:
        if self._flow and self._flow["status"] in {"pending", "exchanging"}:
            self._flow["status"] = status
            self._flow.pop("verifier", None)
            self._flow.pop("state", None)
        if self._server:
            self._server.close()
            # Do not await active client transports from inside their own
            # callback; the callback closes its writer after completing.
            self._server = None
        if (
            self._expiry_task
            and self._expiry_task is not asyncio.current_task()
        ):
            self._expiry_task.cancel()
        self._expiry_task = None

    async def _expire(self, flow_id: str) -> None:
        await asyncio.sleep(AUTH_TTL)
        async with self._lock:
            if self._flow and self._flow["flow_id"] == flow_id:
                await self._stop_flow("expired")

    async def _callback(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        message, status = "Authorization failed. Return to QwenPaw.", 400
        try:
            peer = writer.get_extra_info("peername")
            if not peer or peer[0] != "127.0.0.1":
                raise CommunityConnectionError("invalid_callback")
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            first = raw.decode("ascii").split("\r\n", 1)[0].split()
            if len(first) != 3 or first[0] != "GET":
                raise CommunityConnectionError("invalid_callback")
            parsed = urlsplit(first[1])
            if parsed.scheme or parsed.netloc:
                raise CommunityConnectionError("invalid_callback")
            query = parse_qs(parsed.query)
            await self.complete(parsed.path, query)
            message, status = (
                "Connected. You can close this window and return to QwenPaw.",
                200,
            )
        except (
            CommunityConnectionError,
            ValueError,
            UnicodeError,
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            pass
        finally:
            body = message.encode()
            reason = "OK" if status == 200 else "Bad Request"
            headers = (
                f"HTTP/1.1 {status} {reason}\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n"
                "Cache-Control: no-store\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            )
            writer.write(headers.encode() + body)
            try:
                await writer.drain()
            except (OSError, ConnectionError):
                pass
            writer.close()
            await writer.wait_closed()

    async def complete(
        self,
        callback_path: str,
        query: dict[str, list[str]],
    ) -> None:
        """Consume exactly one matching callback before exchanging the code."""
        async with self._lock:
            flow = self._flow
            if (
                not flow
                or flow["status"] != "pending"
                or flow["expires_at"] <= time.time()
            ):
                raise CommunityConnectionError("authorization_expired")
            if (
                callback_path != flow["callback_path"]
                or len(query.get("state", [])) != 1
                or not secrets.compare_digest(query["state"][0], flow["state"])
            ):
                raise CommunityConnectionError("invalid_state")
            if "error" in query:
                await self._stop_flow("cancelled")
                raise CommunityConnectionError("authorization_cancelled")
            if len(query.get("code", [])) != 1 or not query["code"][0]:
                raise CommunityConnectionError("missing_code")
            flow["status"] = "exchanging"
            verifier = flow.pop("verifier")
            flow.pop("state", None)
        issued: dict | None = None
        try:
            tokens = await self._request(
                "POST",
                "/api/cli/v1/oauth/token",
                json={
                    "grant_type": "authorization_code",
                    "client_id": self.config.client_id,
                    "code": query["code"][0],
                    "code_verifier": verifier,
                    "redirect_uri": flow["redirect_uri"],
                },
            )
            connection = await self._finalize_login(tokens)
            issued = connection
            async with self._lock:
                if (
                    self._flow is not flow
                    or flow["status"] != "exchanging"
                    or flow["expires_at"] <= time.time()
                ):
                    raise CommunityConnectionError("authorization_cancelled")
                await store.save_connection(
                    connection,
                    authorization_completed=True,
                )
                try:
                    await run_sync_io(credentials.clear_platform_session)
                except (OSError, ValueError):
                    pass
                saved = await run_sync_io(credentials.load)
                if saved["password"]:
                    await run_sync_io(credentials.pause)
                flow["status"] = "completed"
                await self._stop_flow("completed")
        except CommunityConnectionError as exc:
            async with self._lock:
                if self._flow is flow and flow["status"] == "exchanging":
                    flow["error"] = exc.code
                    await self._stop_flow("failed")
            # The code was already exchanged for a live credential before the
            # flow expired/was cancelled; revoke it best-effort so no orphaned
            # token is left behind (mirrors disconnect).
            if issued is not None and exc.code == "authorization_cancelled":
                await self._revoke_token(issued)
            raise

    async def _finalize_login(self, tokens: dict) -> dict:
        """Match platform-cli finalizeLogin before requesting /me."""
        refresh_token = tokens.get("refresh_token")
        if isinstance(refresh_token, str) and refresh_token:
            try:
                tokens = await self._request(
                    "POST",
                    "/api/cli/v1/auth/refresh",
                    json={"refresh_token": refresh_token},
                )
            except CommunityConnectionError:
                # Upstream falls back to the login response if refresh fails.
                # We still validate its token against /me before connecting.
                pass
        return await self._connection_from_tokens(tokens)

    async def _password_login(self, account: str, password: str) -> dict:
        try:
            tokens = await self._request(
                "POST",
                "/api/cli/v1/auth/login",
                json={"account": account, "password": password},
            )
        except CommunityConnectionError as exc:
            if exc.status_code in {400, 401, 403}:
                raise CommunityConnectionError(
                    "credentials_rejected",
                    409,
                ) from exc
            raise
        connection = await self._finalize_login(tokens)
        connection["password_account"] = account
        return connection

    async def connect_password(self, account: str, password: str) -> dict:
        """Validate first; a rejected replacement leaves the old login intact."""
        if not self.config.configured:
            raise CommunityConnectionError("not_configured", 409)
        account = account.strip()
        async with self._lock:
            saved = await run_sync_io(credentials.load)
            if not password and account == saved["account"]:
                password = saved["password"]
            if (
                not account
                or not password
                or len(account) > 320
                or len(password) > 4096
            ):
                raise CommunityConnectionError("credentials_required", 422)
            self._credential_revision += 1
            revision = self._credential_revision
        connection = await self._password_login(account, password)
        try:
            async with self._lock:
                if (
                    revision != self._credential_revision
                    or self._closed.is_set()
                ):
                    raise CommunityConnectionError("connection_changed", 409)
                await self._stop_flow("cancelled")
                await run_sync_io(credentials.save, account, password)
                await store.save_connection(
                    connection,
                    authorization_completed=True,
                )
                try:
                    await run_sync_io(credentials.clear_platform_session)
                except (OSError, ValueError):
                    pass
        except CommunityConnectionError:
            await self._revoke_token(connection)
            raise
        return {"connected": True}

    async def clear_credentials(self) -> dict:
        """Forget saved password and disable deployment-env auto-login."""
        async with self._lock:
            self._credential_revision += 1
            await run_sync_io(credentials.clear)
        return {"cleared": True}

    async def _password_reconnect(
        self,
        connection: dict | None = None,
    ) -> dict | None:
        revision = self._credential_revision
        saved = await run_sync_io(credentials.load)
        if (
            saved["state"] != "active"
            or not saved["account"]
            or not saved["password"]
        ):
            return None
        if (
            connection
            and connection.get("password_account") != saved["account"]
        ):
            return None
        try:
            renewed = await self._password_login(
                saved["account"],
                saved["password"],
            )
        except CommunityConnectionError as exc:
            if exc.code in {
                "credentials_rejected",
                "permission_not_granted",
                "authorization_expired",
            }:
                async with self._lock:
                    if revision == self._credential_revision:
                        await run_sync_io(credentials.pause, rejected=True)
            raise
        try:
            async with self._lock:
                if (
                    revision != self._credential_revision
                    or self._closed.is_set()
                ):
                    raise CommunityConnectionError("connection_changed", 409)
                current = await store.get_connection()
                if connection:
                    if (
                        not current
                        or current["connection_id"]
                        != connection["connection_id"]
                    ):
                        raise CommunityConnectionError(
                            "connection_changed",
                            409,
                        )
                    if renewed["account_id"] != current["account_id"]:
                        await run_sync_io(credentials.pause, rejected=True)
                        raise CommunityConnectionError("account_changed", 409)
                    renewed["connection_id"] = current["connection_id"]
                elif current:
                    raise CommunityConnectionError("connection_changed", 409)
                await store.save_connection(
                    renewed,
                    authorization_completed=True,
                )
                try:
                    await run_sync_io(credentials.clear_platform_session)
                except (OSError, ValueError):
                    pass
        except CommunityConnectionError:
            await self._revoke_token(renewed)
            raise
        return renewed

    async def ensure_password_connection(self) -> None:
        """Resume a saved/env login after restart, unless explicitly paused."""
        if not self.config.configured:
            return
        async with self._refresh_lock:
            if self._flow and self._flow["status"] in {
                "pending",
                "exchanging",
            }:
                return
            if self._platform_session_provider is not None:
                resolved = await self._resolve_connection(
                    require_token=False,
                )
                if resolved.connection is not None:
                    return
            if not await store.get_connection():
                await self._password_reconnect()

    async def _connection_from_tokens(
        self,
        tokens: dict,
        previous: dict | None = None,
        *,
        platform_url: str | None = None,
    ) -> dict:
        access = tokens.get("access_token")
        if (
            not isinstance(access, str)
            or not access
            or str(tokens.get("token_type", "Bearer")).lower() != "bearer"
        ):
            raise CommunityConnectionError("invalid_token_response", 502)
        base = normalize_platform_url(
            platform_url or self._default_platform_url,
        )
        me = await self._request(
            "GET",
            "/api/cli/v1/me",
            token=access,
            platform_url=base,
        )
        user = me.get("user") or {}
        if not isinstance(user, dict):
            raise CommunityConnectionError("missing_account_identity", 502)
        account_id = user.get("id") or me.get("user_id")
        if (
            not isinstance(account_id, (str, int))
            or isinstance(account_id, bool)
            or not str(account_id)
        ):
            raise CommunityConnectionError("missing_account_identity", 502)
        if previous and str(account_id) != previous["account_id"]:
            raise CommunityConnectionError("account_changed", 409)
        try:
            expires_in = max(0, int(tokens.get("expires_in") or 0))
        except (ValueError, TypeError) as exc:
            raise CommunityConnectionError(
                "invalid_token_response",
                502,
            ) from exc
        return {
            "account_id": str(account_id),
            "display_name": str(
                user.get("display_name") or me.get("username") or account_id,
            )[:200],
            "avatar_url": safe_avatar_url(
                me.get("avatar_url") or user.get("avatar_url"),
            ),
            "access_token": access,
            "refresh_token": tokens.get("refresh_token")
            or (previous or {}).get("refresh_token"),
            "expires_at": time.time() + expires_in if expires_in else None,
            "sync_enabled": (previous or {}).get(
                "sync_enabled",
                self.config.messages_enabled,
            ),
            "message_types": (previous or {}).get(
                "message_types",
                store.MESSAGE_TYPES,
            ),
            "connection_id": (previous or {}).get("connection_id")
            or str(uuid.uuid4()),
            "platform_url": base,
        }

    async def _fresh_connection(
        self,
        *,
        force_refresh: bool = False,
        expected_connection_id: str | None = None,
    ) -> dict:
        async with self._refresh_lock:
            resolved = await self._resolve_connection(
                force_refresh=force_refresh,
                expected_connection_id=expected_connection_id,
                require_token=True,
            )
            if resolved.connection is None:
                if resolved.error == "connection_changed":
                    raise CommunityConnectionError("connection_changed", 409)
                if resolved.signed_out:
                    raise CommunityConnectionError(
                        "authorization_expired",
                        401,
                    )
                raise CommunityConnectionError("not_connected", 409)
            if resolved.error == "connection_changed":
                raise CommunityConnectionError("connection_changed", 409)
            if resolved.unavailable or not resolved.access_token:
                code = resolved.error or "authorization_expired"
                status = (
                    401
                    if code == "authorization_expired"
                    else (409 if code == "connection_changed" else 502)
                )
                raise CommunityConnectionError(code, status)
            connection = dict(resolved.connection)
            connection["access_token"] = resolved.access_token
            if resolved.expires_at is not None:
                connection["expires_at"] = resolved.expires_at
            return connection

    async def _revoke_token(self, connection: dict) -> bool:
        """Best-effort remote revoke of an already-issued credential."""
        token = connection.get("refresh_token") or connection.get(
            "access_token",
        )
        if not token:
            return False
        try:
            await self._request(
                "POST",
                "/api/cli/v1/oauth/revoke",
                token=connection.get("access_token"),
                platform_url=connection.get(
                    "platform_url",
                    self._default_platform_url,
                ),
                json={
                    "token": token,
                    "token_type_hint": (
                        "refresh_token"
                        if connection.get("refresh_token")
                        else "access_token"
                    ),
                },
            )
            return True
        except CommunityConnectionError:
            return False

    async def disconnect(self) -> dict:
        old = None
        old_session = None
        async with self._lock:
            self._credential_revision += 1
            saved = await run_sync_io(credentials.load)
            if saved["password"]:
                await run_sync_io(credentials.pause)
            await self._stop_flow("cancelled")
            old = await store.get_connection()
            if old and old.get("source") == "platform_hosted":
                old_session = await run_sync_io(
                    credentials.load_platform_session,
                )
            try:
                await run_sync_io(credentials.clear_platform_session)
            except (OSError, ValueError):
                pass
            await store.disconnect()
        revoked = old is None
        if old and old.get("source") == "platform_hosted":
            if old_session and old_session.get("account_id") == old.get(
                "account_id",
            ):
                revoked = await self._revoke_token(
                    {**old, **old_session},
                )
            else:
                revoked = True
        elif old and old.get("source") == "platform":
            revoked = True
        elif old:
            revoked = await self._revoke_token(old)
        return {"disconnected": True, "remote_revoked": revoked}

    async def set_sync(
        self,
        enabled: bool | None = None,
        message_types: Sequence[str] | None = None,
    ) -> dict:
        if message_types is not None and any(
            kind not in store.MESSAGE_TYPES for kind in message_types
        ):
            raise CommunityConnectionError("invalid_message_type", 422)
        if enabled and (
            not self.config.configured or not self.config.messages_enabled
        ):
            raise CommunityConnectionError("messages_not_configured", 409)
        async with self._lock:
            connection = await store.get_connection()
            if not connection:
                raise CommunityConnectionError("not_connected", 409)
            if enabled is not None:
                connection["sync_enabled"] = enabled
            if message_types is not None:
                connection["message_types"] = list(
                    dict.fromkeys(message_types),
                )
            saved = await store.save_connection(
                connection,
                expected_account_id=connection["account_id"],
                expected_connection_id=connection["connection_id"],
            )
            if not saved:
                raise CommunityConnectionError("connection_changed", 409)
        return {
            "sync_enabled": connection.get("sync_enabled", False),
            "message_types": connection.get(
                "message_types",
                store.MESSAGE_TYPES,
            ),
        }

    async def _anonymous_get(
        self,
        path: str,
        platform_url: str | None,
        **kwargs,
    ) -> dict:
        base = normalize_platform_url(
            platform_url or self._default_platform_url,
        )
        data = await self._request(
            "GET",
            path,
            platform_url=base,
            **kwargs,
        )
        payload = data.get("data")
        if not isinstance(payload, dict):
            raise CommunityConnectionError(
                "invalid_platform_response",
                502,
            )
        return payload

    # Public reads may fall back; account-bound reads must stay private.
    # pylint: disable=too-many-branches
    async def community_request(
        self,
        method: str,
        path: str,
        *,
        account_id: str | None = None,
        personalized: bool = False,
        platform_url: str | None = None,
        **kwargs,
    ) -> dict:
        """Proxy community routes without exposing credentials."""
        if method == "GET" and not personalized and account_id is None:
            return await self._anonymous_get(path, platform_url, **kwargs)
        try:
            connection = await self._fresh_connection()
        except CommunityConnectionError as exc:
            if method == "GET" and account_id is None:
                return await self._anonymous_get(
                    path,
                    platform_url,
                    **kwargs,
                )
            if exc.code == "not_connected":
                raise CommunityConnectionError(
                    "connection_changed",
                    409,
                ) from exc
            raise
        if (method != "GET" or account_id is not None) and (
            not connection or connection.get("account_id") != account_id
        ):
            raise CommunityConnectionError("connection_changed", 409)
        base = normalize_platform_url(
            connection.get(
                "platform_url",
                platform_url or self._default_platform_url,
            ),
        )
        try:
            data = await self._request(
                method,
                path,
                token=connection["access_token"],
                platform_url=base,
                **kwargs,
            )
        except CommunityConnectionError as exc:
            # A failed write may have posted already; never retry it.
            if method != "GET" or exc.code != "authorization_expired":
                raise
            try:
                refreshed = await self._fresh_connection(
                    force_refresh=True,
                    expected_connection_id=connection["connection_id"],
                )
                if (
                    refreshed.get("connection_id")
                    != connection["connection_id"]
                    or refreshed.get("account_id") != connection["account_id"]
                ):
                    raise CommunityConnectionError(
                        "connection_changed",
                        409,
                    )
                connection = refreshed
                base = normalize_platform_url(
                    connection.get("platform_url", base),
                )
                data = await self._request(
                    method,
                    path,
                    token=connection["access_token"],
                    platform_url=base,
                    **kwargs,
                )
            except CommunityConnectionError:
                if account_id is not None:
                    raise
                return await self._anonymous_get(
                    path,
                    platform_url,
                    **kwargs,
                )
        current = await store.get_connection()
        if (
            not current
            or current.get("connection_id") != connection["connection_id"]
        ):
            raise CommunityConnectionError("connection_changed", 409)
        payload = data.get("data")
        if not isinstance(payload, dict):
            raise CommunityConnectionError("invalid_platform_response", 502)
        return payload

    async def _message_page(
        self,
        connection: dict,
        endpoint: str,
        page: int,
    ) -> tuple[dict, dict]:
        """Read one page, refreshing an expired token at most once."""
        params = {
            "page": page,
            "page_size": PAGE_SIZE,
            "mark_read": "false",
        }
        base = normalize_platform_url(
            connection.get("platform_url", self._default_platform_url),
        )
        try:
            data = await self._request(
                "GET",
                f"/api/v1/messages/{endpoint}",
                token=connection["access_token"],
                platform_url=base,
                params=params,
            )
        except CommunityConnectionError as exc:
            if exc.code != "authorization_expired":
                raise
            refreshed = await self._fresh_connection(
                force_refresh=True,
                expected_connection_id=connection["connection_id"],
            )
            if (
                refreshed.get("connection_id") != connection["connection_id"]
                or refreshed.get("account_id") != connection["account_id"]
            ):
                raise CommunityConnectionError("connection_changed", 409)
            connection = refreshed
            base = normalize_platform_url(
                connection.get("platform_url", self._default_platform_url),
            )
            data = await self._request(
                "GET",
                f"/api/v1/messages/{endpoint}",
                token=connection["access_token"],
                platform_url=base,
                params=params,
            )
        payload = data.get("data") or {}
        if not isinstance(payload, dict) or not isinstance(
            payload.get("items"),
            list,
        ):
            raise CommunityConnectionError("invalid_message_response", 502)
        return payload, connection

    async def sync_once(self) -> dict:
        if not self.config.configured or not self.config.messages_enabled:
            raise CommunityConnectionError("messages_not_configured", 409)
        if self._sync_lock.locked():
            return {"status": "running", "inserted": 0}
        async with self._sync_lock:
            connection: dict | None = None
            try:
                connection = await self._fresh_connection()
                if not connection.get("sync_enabled"):
                    return {"status": "disabled", "inserted": 0}
                base = normalize_platform_url(
                    connection.get("platform_url", self._default_platform_url),
                )
                state = await store.get_sync_state()
                cursor = dict(state.get("cursor") or {})
                inserted = 0
                for kind, endpoint in (
                    ("comments", "comment-replies"),
                    ("mentions", "mentions"),
                    ("interactions", "interactions"),
                    ("feedback", "feedback"),
                    ("notifications", "notifications"),
                ):
                    current = await store.get_connection()
                    if not current or kind not in current.get(
                        "message_types",
                        store.MESSAGE_TYPES,
                    ):
                        continue
                    progress = dict(cursor.get(kind) or {})
                    initial = not progress.get("initialized")
                    page = max(1, int(progress.get("next_page") or 1))
                    head = progress.get("head_id")
                    checkpoint = progress.get("checkpoint")
                    finished = False
                    for _ in range(PAGES_PER_SYNC):
                        current = await store.get_connection()
                        if (
                            not current
                            or current.get("connection_id")
                            != connection["connection_id"]
                        ):
                            raise CommunityConnectionError(
                                "connection_changed",
                                409,
                            )
                        if not current.get("sync_enabled"):
                            return {"status": "disabled", "inserted": inserted}
                        if kind not in current.get(
                            "message_types",
                            store.MESSAGE_TYPES,
                        ):
                            break
                        payload, connection = await self._message_page(
                            connection,
                            endpoint,
                            page,
                        )
                        items = payload["items"]
                        events, head, finished = _page_events(
                            kind,
                            items,
                            initial=initial,
                            head=head,
                            checkpoint=checkpoint,
                            platform_url=base,
                        )
                        page += 1
                        total = payload.get("total")
                        finished = (
                            finished
                            or len(items) < PAGE_SIZE
                            or (
                                isinstance(total, int)
                                and (page - 1) * PAGE_SIZE >= total
                            )
                        )
                        cursor[kind] = {
                            "checkpoint": head if finished else checkpoint,
                            "head_id": None if finished else head,
                            "next_page": 1 if finished else page,
                            "initialized": not initial or finished,
                        }
                        inserted += await store.ingest(
                            connection["account_id"],
                            events,
                            cursor,
                            connection_id=connection["connection_id"],
                        )
                        if finished:
                            break
                return {
                    "status": "synced",
                    "inserted": inserted,
                    "catching_up": any(
                        value.get("next_page", 1) > 1
                        for value in cursor.values()
                    ),
                }
            except CommunityConnectionError as exc:
                target = connection or await store.get_connection()
                if target:
                    await store.update_sync_state(
                        target["account_id"],
                        {
                            "last_error": exc.code,
                            "last_attempt_at": time.time(),
                        },
                        connection_id=target.get("connection_id"),
                    )
                if exc.code == "not_connected":
                    return {"status": "disabled", "inserted": 0}
                if exc.code == "authorization_expired" and target is None:
                    return {"status": "disabled", "inserted": 0}
                raise

    async def _revalidate_platform_scope(self) -> None:
        if self._platform_session_provider is None:
            return
        stored = await store.get_connection()
        if not stored or stored.get("source") != "platform":
            return
        revision = self._credential_revision
        snapshot = await self._platform_snapshot(force_refresh=False)
        if snapshot.status == "signed_out":
            await self._clear_confirmed_platform_logout(revision)

    async def inbox_snapshot(self) -> tuple[list[dict], str | None]:
        await self._revalidate_platform_scope()
        return await store.inbox_snapshot()

    async def mark_read(self, event_ids: list[str] | None = None) -> int:
        await self._revalidate_platform_scope()
        return await store.mark_read(event_ids)

    async def delete_event(self, event_id: str) -> bool:
        await self._revalidate_platform_scope()
        return await store.delete_event(event_id)

    async def poll_loop(self) -> None:
        """Poll with backoff without interrupting the Agent runtime."""
        failures = 0
        while not self._closed.is_set():
            retry_after: float | None = None
            try:
                await self.ensure_password_connection()
                if self.config.configured and self.config.messages_enabled:
                    await self.sync_once()
                failures = 0
            except CommunityConnectionError as exc:
                failures = min(failures + 1, 5)
                retry_after = exc.retry_after
            except Exception:
                failures = min(failures + 1, 5)
            delay = min(
                1800,
                self.config.interval * (2**failures),
            ) + secrets.randbelow(16)
            if retry_after is not None:
                # Honour the server's Retry-After as a floor on top of the
                # normal exponential backoff (still capped at 30 minutes).
                delay = max(delay, min(1800, retry_after))
            try:
                await asyncio.wait_for(self._closed.wait(), delay)
            except asyncio.TimeoutError:
                pass

    async def close(self) -> None:
        self._closed.set()
        async with self._lock:
            await self._stop_flow("cancelled")
