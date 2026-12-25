# -*- coding: utf-8 -*-
"""Shared credential helpers for web search providers."""

from __future__ import annotations

from pathlib import Path
from stat import S_ISLNK, S_ISREG

import yaml

from ....config.context import get_current_workspace_dir
from ....drivers.credentials.store import AsyncCredentialStore
from ....drivers.credentials.types import CredentialRecord
from ....drivers.errors import CredentialNotFoundError
from ....plugins._web_search import valid
from ....security.secret_store import is_encrypted, mask_secret_value
from ....utils.io_utils import run_sync_io


def search_credential_path(workspace: Path) -> Path:
    """Only a missing entry is eligible for a fresh credential store."""
    path = workspace / "credentials.yaml"
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return path
    if S_ISLNK(mode):
        mode = path.stat().st_mode
    if not S_ISREG(mode):
        raise OSError("Invalid search credential path")
    # The shared store treats empty and null documents as new stores.
    # Inspect only the root event here. The store validates the full mapping.
    with path.open("rb") as stream:
        for event in yaml.parse(stream, Loader=yaml.SafeLoader):
            if isinstance(
                event,
                (yaml.StreamStartEvent, yaml.DocumentStartEvent),
            ):
                continue
            if isinstance(event, yaml.MappingStartEvent):
                return path
            break
    raise OSError("Invalid search credential document")


def builtin_api_key(record: CredentialRecord | None) -> str:
    """Distinguish absent optional keys from malformed stored values."""
    key = record.secrets.get("api_key", "") if record else ""
    if not isinstance(key, str) or is_encrypted(key):
        raise InvalidSettings("Credential unavailable")
    return key


async def read_optional_api_key(ref: str) -> str | None:
    """Read an optional ``api_key`` secret from the current agent's store.

    Resolves the workspace credentials path and performs all filesystem /
    store work in a worker thread so the event loop stays unblocked.
    Returns ``None`` when the workspace is unset, the credential is missing,
    or the secret is blank. Providers should not maintain their own
    plaintext key caches — the shared store owns that lifecycle.
    """
    workspace_dir = get_current_workspace_dir()
    if not workspace_dir:
        return None

    def _read() -> str | None:
        store = AsyncCredentialStore(search_credential_path(workspace_dir))
        try:
            record = store.get_sync(ref)
        except CredentialNotFoundError:
            return None
        return builtin_api_key(record) or None

    try:
        return await run_sync_io(_read)
    except Exception:
        # Store exceptions can include raw lines from the credentials file.
        raise InvalidSettings("Credential unavailable") from None


__all__ = [
    "builtin_api_key",
    "read_optional_api_key",
    "search_credential_path",
]


class SettingsConflict(Exception):
    """The form no longer matches the live registration."""


class InvalidSettings(ValueError):
    """Only field names may be included in this error."""


async def plugin_settings(store, adapter, *, form=False, changes=None):
    """Read, project or update a single provider record."""

    def guard():
        if not adapter.active:
            raise SettingsConflict

    guard()
    spec = adapter.spec
    ref = f"tool/web_search/plugins/{adapter.plugin_id}/{spec.id}"
    try:
        record = await store.get(ref)
    except CredentialNotFoundError:
        record = CredentialRecord(ref=ref, kind="static")
    guard()
    public, secrets = dict(record.public), dict(record.secrets)
    fields = {item["name"]: item for item in spec.config_fields}
    if changes is not None:
        for key, target, other in (
            ("values", public, secrets),
            ("secret_changes", secrets, public),
        ):
            group = changes[key]
            if not isinstance(group, dict):
                raise InvalidSettings("Invalid field group")
            for name, value in group.items():
                if name not in fields or (
                    (fields[name]["type"] == "password") != (target is secrets)
                ):
                    raise SettingsConflict
                field = fields[name]
                if (
                    value is None
                    and field["type"] == "number"
                    and not field.get("required")
                ):
                    target.pop(name, None)
                    other.pop(name, None)
                    continue
                if not valid(field, value):
                    raise InvalidSettings(name)
                previous = secrets.get(name)
                if (
                    target is secrets
                    and value
                    and (
                        is_encrypted(value)
                        or (
                            isinstance(previous, str)
                            and value == mask_secret_value(previous)
                        )
                    )
                ):
                    raise InvalidSettings(name)
                other.pop(name, None)
                if target is secrets and value == "":
                    target.pop(name, None)
                else:
                    target[name] = value
    settings = {}
    reset = []
    for name, field in fields.items():
        secret = field["type"] == "password"
        source, wrong = (secrets, public) if secret else (public, secrets)
        value = source.get(name, field.get("default"))
        if secret and isinstance(value, str) and is_encrypted(value):
            raise InvalidSettings(name)
        if name in wrong or (name in source and not valid(field, value)):
            if not form:
                raise InvalidSettings(name)
            reset.append(name)
            continue
        if (
            not form
            and field.get("required")
            and (value is None or isinstance(value, str) and not value.strip())
        ):
            raise InvalidSettings(name)
        if value is not None:
            settings[name] = value
    if form:
        return dict(
            config_fields=spec.config_fields,
            values={k: v for k, v in settings.items() if k not in secrets},
            configured_secrets=[k for k in settings if k in secrets],
            reset_fields=reset,
        )
    # Equality alone treats False, 0 and 0.0 as the same persisted value.
    if (
        public != record.public
        or secrets != record.secrets
        or any(
            type(v) is not type(record.public.get(k))
            for k, v in public.items()
        )
    ):
        guard()
        await store.put(
            CredentialRecord(
                ref=ref,
                kind=record.kind,
                public=public,
                secrets=secrets,
                meta=record.meta,
            ),
        )
    return settings
