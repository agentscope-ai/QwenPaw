# -*- coding: utf-8 -*-
"""Authentication and account storage for QwenPaw Hub."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from .user_profile import HubUserProfile
from .credentials import TenantCredentialVault
from .database import (
    connect_hub_database,
    ensure_tenant,
    initialize_hub_database,
    utc_now,
)

_PASSWORD_ITERATIONS = 600_000
_TOKEN_TTL_SECONDS = 7 * 24 * 60 * 60


class HubDatabaseBusyError(RuntimeError):
    """Raised when SQLite cannot acquire the Hub write lock in time."""


@dataclass(frozen=True)
class HubUser:
    """Authenticated QwenPaw Hub identity."""

    user_id: str
    username: str
    role: str
    disabled: bool
    token_version: int
    profile: dict[str, object]
    preferences: dict[str, object]
    metadata: dict[str, object]
    revision: int
    last_login_at: str | None
    created_at: str
    updated_at: str
    admin_note: str = ""

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def to_dict(self) -> dict[str, object]:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "role": self.role,
            "disabled": self.disabled,
            "profile": self.profile,
            "preferences": self.preferences,
            "metadata": self.metadata,
            "revision": self.revision,
            "last_login_at": self.last_login_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_admin_dict(self) -> dict[str, object]:
        """Include the private account note for administrator endpoints."""
        return {**self.to_dict(), "admin_note": self.admin_note}


@dataclass(frozen=True)
class _PreparedUser:
    """Password material prepared before opening a write transaction."""

    user_id: str
    username: str
    password_hash: str
    password_salt: str
    created_at: str


class HubAuthService:  # pylint: disable=too-many-public-methods
    """Persist users and issue versioned HMAC bearer tokens."""

    def __init__(
        self,
        database_path: Path,
        credential_vault: TenantCredentialVault,
    ) -> None:
        self.database_path = database_path
        self.credential_vault = credential_vault
        self._registration_lock = threading.Lock()
        initialize_hub_database(database_path)
        with self._connect() as connection:
            connection.execute(
                "UPDATE hub_users SET profile_json = json_set("
                "profile_json, '$.workspace_dir', ?) "
                "WHERE json_type(profile_json, '$.workspace_dir') IS NULL",
                (HubUserProfile().workspace_dir,),
            )
        self._token_secret = self.credential_vault.get_or_create_system_secret(
            "TOKEN_SIGNING_SECRET",
        ).encode("ascii")

    def _connect(self) -> sqlite3.Connection:
        return connect_hub_database(self.database_path)

    def status(self) -> dict[str, object]:
        """Return public bootstrap and registration state."""
        has_users = self.user_count() > 0
        mode = self.registration_mode()
        return {
            "enabled": True,
            "has_users": has_users,
            "bootstrap_required": not has_users,
            "registration_enabled": mode != "closed",
            "registration_mode": mode,
            "mode": "hub",
        }

    def user_count(self) -> int:
        with self._connect() as connection:
            return self._user_count(connection)

    def has_enabled_admin(self) -> bool:
        """Return whether public startup has an initialized administrator."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM hub_users "
                "WHERE role = 'admin' AND disabled = 0 "
                "AND deleted_at IS NULL LIMIT 1",
            ).fetchone()
        return row is not None

    def registration_mode(
        self,
        connection: sqlite3.Connection | None = None,
    ) -> str:
        """Return the single authoritative self-registration policy."""
        if connection is not None:
            return self._registration_mode(connection)
        with self._connect() as current:
            return self._registration_mode(current)

    def registration_enabled(self) -> bool:
        with self._connect() as connection:
            return self._registration_enabled(connection)

    def register(self, username: str, password: str) -> tuple[HubUser, str]:
        """Bootstrap the first admin or register a user when enabled."""
        with self._connect() as connection:
            has_users = self._user_count(connection) > 0
            if has_users and not self._registration_enabled(connection):
                raise PermissionError("Registration is disabled.")
        prepared = self.prepare_user(username, password)
        with self._registration_lock:
            try:
                with self._connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    first_user = self._user_count(connection) == 0
                    if not first_user and not self._registration_enabled(
                        connection,
                    ):
                        raise PermissionError("Registration is disabled.")
                    role = (
                        "admin"
                        if first_user
                        else self._registration_default_role(connection)
                    )
                    user = self._insert_user(connection, prepared, role)
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    f"Username already exists: {prepared.username}",
                ) from exc
            except sqlite3.OperationalError as exc:
                self._raise_database_busy(exc)
        return user, self.create_token(user)

    def initialize_admin(self, username: str, password: str) -> HubUser:
        """Create the first administrator from a trusted local command."""
        prepared = self.prepare_user(username, password)
        with self._registration_lock:
            try:
                with self._connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    if self._user_count(connection) > 0:
                        raise PermissionError("Hub is already initialized.")
                    return self._insert_user(
                        connection,
                        prepared,
                        "admin",
                    )
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    f"Username already exists: {prepared.username}",
                ) from exc
            except sqlite3.OperationalError as exc:
                self._raise_database_busy(exc)

    @staticmethod
    def _registration_default_role(
        connection: sqlite3.Connection,
    ) -> str:
        row = connection.execute(
            "SELECT value_json FROM hub_settings WHERE key = ?",
            ("registration_default_role",),
        ).fetchone()
        if row is None:
            return "user"
        return str(json.loads(str(row["value_json"])))

    def create_user(
        self,
        *,
        username: str,
        password: str,
        role: str = "user",
        admin_note: str = "",
    ) -> HubUser:
        """Create an account with a stable ID and PBKDF2 password hash."""
        prepared = self.prepare_user(username, password)
        if role not in {"admin", "user"}:
            raise ValueError(f"Invalid role: {role}")
        try:
            with self._connect() as connection:
                return self._insert_user(
                    connection,
                    prepared,
                    role,
                    admin_note,
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                f"Username already exists: {prepared.username}",
            ) from exc

    def insert_user(
        self,
        connection: sqlite3.Connection,
        prepared: _PreparedUser,
    ) -> str:
        """Insert a prepared ordinary member in the caller's transaction."""
        return self._insert_user(connection, prepared, "user").user_id

    def prepare_user(self, username: str, password: str) -> _PreparedUser:
        """Validate and hash credentials before a database write lock."""
        normalized_username = username.strip()
        self._validate_credentials(normalized_username, password)
        salt = secrets.token_bytes(16)
        return _PreparedUser(
            user_id=uuid.uuid4().hex,
            username=normalized_username,
            password_hash=self._hash_password(password, salt),
            password_salt=salt.hex(),
            created_at=utc_now(),
        )

    def _insert_user(
        self,
        connection: sqlite3.Connection,
        prepared: _PreparedUser,
        role: str,
        admin_note: str = "",
    ) -> HubUser:
        """Insert one prepared user through the caller-owned transaction."""
        ensure_tenant(
            connection,
            f"personal-{prepared.user_id}",
            tenant_type="personal",
            display_name=prepared.username,
        )
        connection.execute(
            """
            INSERT INTO hub_users(
                user_id, username, password_hash, password_salt,
                role, disabled, token_version, profile_json,
                preferences_json, metadata_json, revision,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 0, 1, ?, ?, ?, 1, ?, ?)
            """,
            (
                prepared.user_id,
                prepared.username,
                prepared.password_hash,
                prepared.password_salt,
                role,
                HubUserProfile().model_dump_json(),
                '{"schema_version":1}',
                json.dumps(
                    {"schema_version": 1, "admin_note": admin_note.strip()},
                ),
                prepared.created_at,
                prepared.created_at,
            ),
        )
        row = connection.execute(
            "SELECT * FROM hub_users WHERE user_id = ?",
            (prepared.user_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(
                f"Failed to load created user: {prepared.user_id}",
            )
        return self._user_from_row(row)

    @staticmethod
    def _user_count(connection: sqlite3.Connection) -> int:
        row = connection.execute(
            "SELECT COUNT(*) AS count FROM hub_users "
            "WHERE deleted_at IS NULL",
        ).fetchone()
        return int(row["count"])

    @staticmethod
    def _registration_enabled(connection: sqlite3.Connection) -> bool:
        return HubAuthService._registration_mode(connection) == "open"

    @staticmethod
    def _registration_mode(connection: sqlite3.Connection) -> str:
        row = connection.execute(
            "SELECT value_json FROM hub_settings WHERE key = ?",
            ("registration_mode",),
        ).fetchone()
        return json.loads(row["value_json"]) if row else "closed"

    @staticmethod
    def _raise_database_busy(exc: sqlite3.OperationalError) -> NoReturn:
        error_code = getattr(exc, "sqlite_errorcode", None)
        base_code = error_code & 0xFF if isinstance(error_code, int) else None
        if base_code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise HubDatabaseBusyError(
                "Hub database is busy; retry shortly.",
            ) from exc
        raise exc

    def authenticate(
        self,
        username: str,
        password: str,
    ) -> tuple[HubUser, str]:
        """Verify credentials and return a fresh bearer token."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM hub_users WHERE username = ? COLLATE NOCASE "
                "AND deleted_at IS NULL",
                (username.strip(),),
            ).fetchone()
        if row is None or bool(row["disabled"]):
            raise PermissionError("Invalid username or password.")
        salt = bytes.fromhex(str(row["password_salt"]))
        actual_hash = self._hash_password(password, salt)
        if not hmac.compare_digest(actual_hash, str(row["password_hash"])):
            raise PermissionError("Invalid username or password.")
        user = self._user_from_row(row)
        login_time = utc_now()
        with self._connect() as connection:
            connection.execute(
                "UPDATE hub_users SET last_login_at = ?, updated_at = ?, "
                "revision = revision + 1 WHERE user_id = ?",
                (login_time, login_time, user.user_id),
            )
        refreshed = self.get_user(user.user_id)
        if refreshed is not None:
            user = refreshed
        return user, self.create_token(user)

    def create_token(self, user: HubUser) -> str:
        """Issue a signed token tied to the user's current token version."""
        now = int(time.time())
        payload = {
            "sub": user.user_id,
            "ver": user.token_version,
            "iat": now,
            "exp": now + _TOKEN_TTL_SECONDS,
        }
        return self.sign_token_payload(payload)

    def sign_token_payload(self, payload: dict[str, object]) -> str:
        """Sign a payload; callers must validate its purpose on receipt."""
        encoded = base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        ).decode("ascii")
        signature = hmac.new(
            self._signing_secret(),
            encoded.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return f"{encoded}.{signature}"

    def read_token_payload(self, token: str) -> dict[str, object] | None:
        """Verify signature and expiry before interpreting token claims."""
        try:
            encoded, signature = token.split(".", 1)
            expected = hmac.new(
                self._signing_secret(),
                encoded.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(signature, expected):
                return None
            payload = json.loads(base64.urlsafe_b64decode(encoded))
            if not isinstance(payload, dict):
                return None
            if int(payload["exp"]) <= int(time.time()):
                return None
            return payload
        except (KeyError, TypeError, ValueError):
            return None

    def token_user(self, payload: dict[str, object]) -> HubUser | None:
        """Apply account revocation to every signed token purpose."""
        try:
            user = self.get_user(str(payload["sub"]))
            if user is None or user.disabled:
                return None
            if user.token_version != int(str(payload["ver"])):
                return None
            return user
        except (KeyError, TypeError, ValueError):
            return None

    def verify_token(self, token: str) -> HubUser | None:
        """Accept account tokens only, never scoped resource sessions."""
        payload = self.read_token_payload(token)
        if payload is None or "purpose" in payload:
            return None
        return self.token_user(payload)

    def list_users(self) -> list[HubUser]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM hub_users WHERE deleted_at IS NULL "
                "ORDER BY created_at, username",
            ).fetchall()
        return [self._user_from_row(row) for row in rows]

    def list_users_page(
        self,
        *,
        page: int,
        page_size: int,
        query: str | None = None,
        role: str | None = None,
        disabled: bool | None = None,
    ) -> tuple[list[HubUser], int]:
        """Return one filtered account page and the matching total."""
        clauses: list[str] = ["deleted_at IS NULL"]
        parameters: list[object] = []
        if query:
            clauses.append("(username LIKE ? OR user_id LIKE ?)")
            pattern = f"%{query}%"
            parameters.extend([pattern, pattern])
        if role:
            if role not in {"admin", "user"}:
                raise ValueError(f"Invalid role: {role}")
            clauses.append("role = ?")
            parameters.append(role)
        if disabled is not None:
            clauses.append("disabled = ?")
            parameters.append(int(disabled))
        where = f" WHERE {' AND '.join(clauses)}"
        with self._connect() as connection:
            total_row = connection.execute(
                f"SELECT COUNT(*) AS count FROM hub_users{where}",
                parameters,
            ).fetchone()
            rows = connection.execute(
                f"SELECT * FROM hub_users{where} "
                "ORDER BY created_at DESC, username "
                "LIMIT ? OFFSET ?",
                (*parameters, page_size, (page - 1) * page_size),
            ).fetchall()
        return (
            [self._user_from_row(row) for row in rows],
            int(total_row["count"]),
        )

    def get_user(self, user_id: str) -> HubUser | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM hub_users WHERE user_id = ? "
                "AND deleted_at IS NULL",
                (user_id,),
            ).fetchone()
        return self._user_from_row(row) if row is not None else None

    def get_users(self, user_ids: set[str]) -> dict[str, HubUser]:
        """Return active users for a batch of user identifiers."""
        if not user_ids:
            return {}
        ordered_ids = sorted(user_ids)
        placeholders = ", ".join("?" for _ in ordered_ids)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM hub_users "
                f"WHERE user_id IN ({placeholders}) "
                f"AND deleted_at IS NULL",
                ordered_ids,
            ).fetchall()
        return {str(row["user_id"]): self._user_from_row(row) for row in rows}

    def update_user(
        self,
        user_id: str,
        *,
        role: str | None = None,
        disabled: bool | None = None,
        actor_user_id: str | None = None,
        profile: dict[str, object] | None = None,
        admin_note: str | None = None,
    ) -> HubUser:
        """Update the account. A note-only edit preserves existing sessions."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM hub_users WHERE user_id = ? "
                "AND deleted_at IS NULL",
                (user_id,),
            ).fetchone()
            if row is None:
                raise KeyError(user_id)
            current = self._user_from_row(row)
            next_profile = HubUserProfile.model_validate(
                {**current.profile, **(profile or {})},
            ).model_dump_json()
            next_role = role if role is not None else current.role
            next_disabled = (
                disabled if disabled is not None else current.disabled
            )
            if next_role not in {"admin", "user"}:
                raise ValueError(f"Invalid role: {next_role}")
            authorization_changed = (
                next_role != current.role or next_disabled != current.disabled
            )
            if actor_user_id == user_id and authorization_changed:
                raise ValueError(
                    "Administrators cannot change their own role or "
                    "account status.",
                )
            if (
                current.is_admin
                and not current.disabled
                and authorization_changed
            ):
                count_row = connection.execute(
                    "SELECT COUNT(*) AS count FROM hub_users "
                    "WHERE role = 'admin' AND disabled = 0 "
                    "AND deleted_at IS NULL",
                ).fetchone()
                if int(count_row["count"]) <= 1:
                    raise ValueError(
                        "The last active administrator cannot be disabled "
                        "or demoted.",
                    )
            note_only = (
                admin_note is not None
                and role is None
                and disabled is None
                and profile is None
            )
            metadata_json = row["metadata_json"]
            if admin_note is not None:
                metadata_json = json.dumps(
                    {**current.metadata, "admin_note": admin_note.strip()},
                )
            connection.execute(
                """
                UPDATE hub_users SET role = ?, disabled = ?, profile_json = ?,
                    metadata_json = ?, token_version = token_version + ?,
                    revision = revision + 1, updated_at = ?
                WHERE user_id = ?
                """,
                (
                    next_role,
                    int(next_disabled),
                    next_profile,
                    metadata_json,
                    int(not note_only),
                    utc_now(),
                    user_id,
                ),
            )
            updated_row = connection.execute(
                "SELECT * FROM hub_users WHERE user_id = ? "
                "AND deleted_at IS NULL",
                (user_id,),
            ).fetchone()
            if updated_row is None:
                raise KeyError(user_id)
            return self._user_from_row(updated_row)

    def change_password(self, user_id: str, password: str) -> HubUser:
        """Replace a user's password and invalidate existing sessions."""
        current = self.get_user(user_id)
        if current is None:
            raise KeyError(user_id)
        self._validate_credentials(current.username, password)
        salt = secrets.token_bytes(16)
        password_hash = self._hash_password(password, salt)
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE hub_users SET password_hash = ?, password_salt = ?,
                    token_version = token_version + 1,
                    revision = revision + 1, updated_at = ?
                WHERE user_id = ? AND deleted_at IS NULL
                """,
                (
                    password_hash,
                    salt.hex(),
                    utc_now(),
                    user_id,
                ),
            )
        updated = self.get_user(user_id)
        if updated is None:
            raise KeyError(user_id)
        return updated

    def _signing_secret(self) -> bytes:
        return self._token_secret

    @staticmethod
    def _hash_password(password: str, salt: bytes) -> str:
        return hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            _PASSWORD_ITERATIONS,
        ).hex()

    @staticmethod
    def _validate_credentials(username: str, password: str) -> None:
        if not username or len(username) > 64:
            raise ValueError("Username must contain 1-64 characters.")
        if len(password) < 8:
            raise ValueError("Password must contain at least 8 characters.")

    @staticmethod
    def _user_from_row(row: sqlite3.Row) -> HubUser:
        metadata = json.loads(str(row["metadata_json"]))
        admin_note = metadata.pop("admin_note", "")
        return HubUser(
            user_id=str(row["user_id"]),
            username=str(row["username"]),
            role=str(row["role"]),
            disabled=bool(row["disabled"]),
            token_version=int(row["token_version"]),
            profile=HubUserProfile.model_validate_json(
                str(row["profile_json"]),
            ).model_dump(),
            preferences=json.loads(str(row["preferences_json"])),
            metadata=metadata,
            admin_note=admin_note,
            revision=int(row["revision"]),
            last_login_at=(
                str(row["last_login_at"])
                if row["last_login_at"] is not None
                else None
            ),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
