# -*- coding: utf-8 -*-
"""Build DriverCard and CredentialRecord objects for Console MCP clients."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

import httpx

from .mcp_binding import (
    binding_plain_keys,
    binding_to_response,
    classify_mcp_binding,
    normalize_secret_key,
    parse_env_template,
    plan_env_ref_bindings,
    restore_masked_value,
    source_binding_from_split,
    split_mcp_binding,
)
from .env_ref import env_ref
from ..constants import (
    CAPABILITY_KIND_TOOL,
    CREDENTIAL_ALIAS_OAUTH,
    CREDENTIAL_ALIAS_STATIC,
    CREDENTIAL_KIND_OAUTH_AUTH_CODE,
    CREDENTIAL_KIND_STATIC,
    POLICY_EFFECT_ASK,
    PROTOCOL_MCP,
    PRINCIPAL_SOURCE_CHANNEL,
    PRINCIPAL_SUBJECT_ALL,
    PRINCIPAL_SUBJECT_USER,
)
from ..contracts import CredentialRef, DriverCard
from ..credentials.types import CredentialRecord
from ..policy_types import DriverPolicy

STATIC_CREDENTIAL_ALIAS = CREDENTIAL_ALIAS_STATIC
OAUTH_CREDENTIAL_ALIAS = CREDENTIAL_ALIAS_OAUTH
OAUTH_TOKEN_FIELDS = frozenset({"access_token", "refresh_token"})


def mcp_credential_ref(client_key: str) -> str:
    return f"mcp/{client_key}"


def mcp_oauth_credential_ref(client_key: str) -> str:
    return f"mcp/{client_key}/oauth"


def build_mcp_credential_record(
    client_key: str,
    client: Any,
    *,
    existing: CredentialRecord | None = None,
) -> CredentialRecord:
    """Build the static MCP credential record from console request data.

    Values that embed a single ``${VAR}`` reference are env-backed and
    never stored as static secrets — they resolve from the process
    environment at runtime (see ``plan_env_ref_bindings``).
    """
    ref = mcp_credential_ref(client_key)
    incoming_env = dict(_read_field(client, "env", {}) or {})
    incoming_headers = dict(_read_field(client, "headers", {}) or {})
    existing_secrets = dict(existing.secrets) if existing else {}
    secrets: dict[str, str] = {}

    for key, value in incoming_env.items():
        if (
            classify_mcp_binding(section="env", key=str(key), value=str(value))
            == "public"
        ):
            continue
        template = parse_env_template(str(value))
        if template is not None and template.is_single:
            continue
        secret_key = str(key)
        secrets[secret_key] = restore_masked_value(
            str(value),
            existing_secrets.get(secret_key, ""),
        )

    used = set(secrets)
    for header, value in incoming_headers.items():
        if (
            classify_mcp_binding(
                section="headers",
                key=str(header),
                value=str(value),
            )
            == "public"
        ):
            continue
        template = parse_env_template(str(value))
        if template is not None and template.is_single:
            continue
        secret_key = normalize_secret_key(str(header), used)
        used.add(secret_key)
        old_value = existing_secrets.get(secret_key, "")
        secrets[secret_key] = restore_masked_value(str(value), old_value)

    now = time.time()
    meta = dict(existing.meta) if existing else {"created_at": now}
    meta["updated_at"] = now
    return CredentialRecord(
        ref=ref,
        kind=CREDENTIAL_KIND_STATIC,
        public={},
        secrets=secrets,
        meta=meta,
    )


def _http_origin(url: str) -> tuple[str, bytes, int, bytes] | None:
    """Use the HTTP client's origin rules; also distinguish URL userinfo."""
    try:
        parsed = httpx.URL(url)
        default_port = {"http": 80, "https": 443}.get(parsed.scheme)
        if default_port is None or not parsed.raw_host:
            return None
        port = parsed.port if parsed.port is not None else default_port
        if not 1 <= port <= 65535:
            return None
        return parsed.scheme, parsed.raw_host, port, parsed.userinfo
    except (httpx.InvalidURL, TypeError, ValueError):
        return None


def merge_mcp_client_fields(
    current: dict[str, Any],
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Retain an opt-in only on the same transport and HTTP origin."""
    changes = {
        key: value for key, value in updates.items() if value is not None
    }
    data = {**current, **changes}
    if (
        data.get("protocol_mode") == "legacy"
        and "protocol_mode" not in changes
    ):
        old, new = current.get("url") or "", data.get("url") or ""
        origin = _http_origin(old)
        if data.get("transport") != current.get("transport") or (
            old != new and (origin is None or origin != _http_origin(new))
        ):
            data["protocol_mode"] = "auto"
    return data


def build_mcp_driver_card(
    client_key: str,
    client: Any,
    credential_ref: str,
    *,
    credential_record: CredentialRecord | None = None,
    existing: DriverCard | None = None,
) -> DriverCard:
    """Build a DriverCard from console MCP create/update request data."""
    current = _card_to_client_data(existing) if existing else {}
    updates = _model_dump(client)
    data = merge_mcp_client_fields(current, updates)
    transport = str(data.get("transport") or "stdio")
    protocol_mode = data.get("protocol_mode", "auto")
    if protocol_mode not in ("auto", "legacy"):
        raise ValueError("protocol_mode must be auto or legacy")
    if protocol_mode == "legacy" and transport != "streamable_http":
        raise ValueError("protocol_mode legacy requires streamable_http")
    secrets = dict(credential_record.secrets) if credential_record else {}

    if transport == "stdio":
        env = dict(data.get("env") or {})
        public_env, secret_env = split_mcp_binding("env", env)
        env_plan = plan_env_ref_bindings(secret_env)
        env_binding = source_binding_from_split(
            public_env,
            {str(key): str(key) for key in env_plan.plain_secrets},
            STATIC_CREDENTIAL_ALIAS,
        )
        env_binding.update(env_plan.env_bindings)
        endpoint: dict[str, Any] = {
            "transport": "stdio",
            "command": str(data.get("command") or ""),
            "args": list(data.get("args") or []),
            "env": env_binding,
        }
        cwd = str(data.get("cwd") or "")
        if cwd:
            endpoint["cwd"] = cwd
        env_aliases = env_plan.env_aliases
    else:
        headers = dict(data.get("headers") or {})
        public_headers, secret_headers = split_mcp_binding("headers", headers)
        header_plan = plan_env_ref_bindings(secret_headers)
        used: set[str] = set()
        secret_refs: dict[str, str] = {}
        for header in header_plan.plain_secrets:
            secret_key = normalize_secret_key(str(header), used)
            used.add(secret_key)
            secret_refs[str(header)] = secret_key
        header_binding = source_binding_from_split(
            public_headers,
            secret_refs,
            STATIC_CREDENTIAL_ALIAS,
        )
        header_binding.update(header_plan.env_bindings)
        endpoint = {
            "transport": transport,
            "url": str(data.get("url") or ""),
            "headers": header_binding,
        }
        if protocol_mode == "legacy":
            endpoint["protocol_mode"] = protocol_mode
        http_timeout = data.get("http_timeout")
        if http_timeout is not None:
            endpoint["http_timeout"] = float(http_timeout)
        _preserve_oauth_authorization_binding(existing, endpoint)
        env_aliases = header_plan.env_aliases

    credentials = _credential_refs_from_existing(existing)
    for alias, ref in list(credentials.items()):
        if ref.ref.startswith("env:"):
            credentials.pop(alias, None)
    if secrets:
        credentials[STATIC_CREDENTIAL_ALIAS] = CredentialRef(
            kind=CREDENTIAL_KIND_STATIC,
            ref=credential_ref,
        )
    else:
        credentials.pop(STATIC_CREDENTIAL_ALIAS, None)
    for alias, var in env_aliases.items():
        credentials[alias] = CredentialRef(
            kind=CREDENTIAL_KIND_STATIC,
            ref=env_ref(var),
        )
    # An explicit manual Authorization replaces OAuth, unless another
    # endpoint binding still uses it. Auxiliary static headers do not.
    oauth_alias = mcp_oauth_alias(existing) if existing is not None else None
    if (
        oauth_alias
        and any(
            name.lower() == "authorization"
            for name in endpoint.get("headers", {})
        )
        and not any(
            isinstance(spec, dict)
            and spec.get("source") == "credential"
            and spec.get("credential") == oauth_alias
            for section in ("headers", "env")
            for spec in endpoint.get(section, {}).values()
        )
    ):
        credentials.pop(oauth_alias, None)
    # Generic DriverPolicy defaults to deny as the low-level safe fallback.
    # Console-created MCP clients default to ask so a newly added external
    # server requires human approval instead of failing silently before the
    # user has configured detailed rules.
    policy = (
        existing.policy
        if existing
        else DriverPolicy(default_effect=POLICY_EFFECT_ASK, rules=[])
    )
    return DriverCard(
        name=client_key,
        protocol=PROTOCOL_MCP,
        endpoint=endpoint,
        credentials=credentials,
        config={
            "display_name": str(data.get("name") or "").strip() or client_key,
            "description": str(data.get("description") or ""),
            "tools": data.get("tools"),
        },
        enabled=bool(data.get("enabled", True)),
        policy=policy,
    )


def _env_aliases_from_credentials(
    credentials: dict[str, CredentialRef],
) -> dict[str, str]:
    """Return alias -> var name for ``env:`` credential refs.

    Preserves the original variable name (case-sensitive) recorded on the
    card, instead of reverse-engineering it from the lowercased alias.
    """
    aliases: dict[str, str] = {}
    for alias, ref in (credentials or {}).items():
        if ref.ref.startswith("env:"):
            aliases[str(alias)] = ref.ref[len("env:") :]
    return aliases


def build_mcp_client_info_payload(
    card: DriverCard,
    credential: CredentialRecord | None,
    oauth_credential: CredentialRecord | None = None,
) -> dict[str, Any]:
    """Return the MCPClientInfo-compatible API response payload."""
    endpoint = card.endpoint
    transport = str(endpoint.get("transport") or "stdio")
    env_aliases = _env_aliases_from_credentials(card.credentials)
    env = binding_to_response(
        endpoint.get("env") or {},
        credential,
        credential_alias=STATIC_CREDENTIAL_ALIAS,
        env_aliases=env_aliases,
    )
    headers = binding_to_response(
        endpoint.get("headers") or {},
        credential,
        credential_alias=STATIC_CREDENTIAL_ALIAS,
        env_aliases=env_aliases,
    )
    return {
        "key": card.name,
        "name": str(card.config.get("display_name") or card.name),
        "description": str(card.config.get("description") or ""),
        "enabled": card.enabled,
        "transport": transport,
        "url": str(endpoint.get("url") or ""),
        "headers": headers,
        "command": str(endpoint.get("command") or ""),
        "args": list(endpoint.get("args") or []),
        "env": env,
        "cwd": str(endpoint.get("cwd") or ""),
        "http_timeout": endpoint.get("http_timeout"),
        "protocol_mode": endpoint.get("protocol_mode", "auto"),
        "tools": card.config.get("tools"),
        "oauth_status": _oauth_status(oauth_credential),
        "access_summary": {
            "default_effect": card.policy.default_effect,
            "overrides_count": sum(
                1
                for rule in card.policy.rules
                if _is_tool_access_override(rule)
            ),
        },
    }


def attach_mcp_oauth_credential(card: DriverCard, ref: str) -> DriverCard:
    """Return a card with OAuth source and bearer header binding."""
    credentials = _credential_refs_from_existing(card)
    alias = mcp_oauth_alias(card) or OAUTH_CREDENTIAL_ALIAS
    credentials[alias] = CredentialRef(
        CREDENTIAL_KIND_OAUTH_AUTH_CODE,
        ref,
    )
    endpoint = dict(card.endpoint)
    if str(endpoint.get("transport") or "stdio") != "stdio":
        headers = {
            name: spec
            for name, spec in (endpoint.get("headers") or {}).items()
            if name.lower() != "authorization"
        }
        headers["Authorization"] = {
            "source": "credential",
            "credential": alias,
            "field": "access_token",
            "format": "Bearer {value}",
        }
        endpoint["headers"] = headers
    return replace(card, endpoint=endpoint, credentials=credentials)


def mcp_oauth_alias(card: DriverCard) -> str | None:
    """Find the declared OAuth credential used by the MCP connection."""
    aliases = [
        alias
        for alias, binding in card.credentials.items()
        if binding.kind == CREDENTIAL_KIND_OAUTH_AUTH_CODE
    ]
    for name, spec in (card.endpoint.get("headers") or {}).items():
        if (
            name.lower() == "authorization"
            and isinstance(spec, dict)
            and spec.get("source") == "credential"
            and spec.get("credential") in aliases
        ):
            return spec["credential"]
    if OAUTH_CREDENTIAL_ALIAS in aliases:
        return OAUTH_CREDENTIAL_ALIAS
    return aliases[0] if len(aliases) == 1 else None


def detach_mcp_oauth_credential(
    card: DriverCard,
    alias: str,
    *,
    remainder_alias: str,
) -> DriverCard:
    """Drop the OAuth binding and keep independent headers and environment."""
    credentials = _credential_refs_from_existing(card)
    credentials.pop(alias)
    endpoint = dict(card.endpoint)
    for section in ("headers", "env"):
        bindings = endpoint.get(section)
        if not isinstance(bindings, dict):
            continue
        updated = dict(bindings)
        for name, spec in bindings.items():
            if (
                not isinstance(spec, dict)
                or spec.get("source") != "credential"
                or spec.get("credential") != alias
            ):
                continue
            if spec.get("field") in OAUTH_TOKEN_FIELDS:
                updated.pop(name)
            else:
                # Older migrations could put ordinary secrets in the same row.
                updated[name] = {**spec, "credential": remainder_alias}
        endpoint[section] = updated
    return replace(card, endpoint=endpoint, credentials=credentials)


def _is_tool_access_override(rule: Any) -> bool:
    if (
        rule.condition is not None
        or rule.target.kind != CAPABILITY_KIND_TOOL
        or not rule.target.name
        or rule.effect not in {"allow", "ask", "deny"}
    ):
        return False
    principal = rule.principal
    if (
        principal.source_type.strip().lower() == PRINCIPAL_SOURCE_CHANNEL
        and principal.subject_type.strip().lower()
        in {PRINCIPAL_SUBJECT_ALL, PRINCIPAL_SUBJECT_USER}
    ):
        return True
    subject = rule.subject.strip()
    return (
        subject == "*"
        or subject.startswith("channel:")
        or subject.startswith("user:")
    )


def _oauth_status(record: CredentialRecord | None) -> dict[str, Any] | None:
    if record is None:
        return None
    access_token = str(record.secrets.get("access_token") or "")
    expires_at = float(record.public.get("expires_at") or 0.0)
    authorized = bool(access_token) and (
        expires_at <= 0 or expires_at > time.time()
    )
    return {
        "authorized": authorized,
        "expires_at": expires_at,
        "scope": str(record.public.get("scope") or ""),
        "client_id": str(record.public.get("client_id") or ""),
    }


def _card_to_client_data(card: DriverCard | None) -> dict[str, Any]:
    if card is None:
        return {}
    endpoint = card.endpoint
    env_aliases = _env_aliases_from_credentials(card.credentials)
    return {
        "name": card.config.get("display_name") or card.name,
        "description": card.config.get("description") or "",
        "enabled": card.enabled,
        "transport": endpoint.get("transport") or "stdio",
        "url": endpoint.get("url") or "",
        "headers": binding_plain_keys(
            endpoint.get("headers") or {},
            credential_alias=STATIC_CREDENTIAL_ALIAS,
            env_aliases=env_aliases,
        ),
        "command": endpoint.get("command") or "",
        "args": list(endpoint.get("args") or []),
        "env": binding_plain_keys(
            endpoint.get("env") or {},
            credential_alias=STATIC_CREDENTIAL_ALIAS,
            env_aliases=env_aliases,
        ),
        "cwd": endpoint.get("cwd") or "",
        "http_timeout": endpoint.get("http_timeout"),
        "protocol_mode": endpoint.get("protocol_mode", "auto"),
    }


def _model_dump(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_unset=True)
    if hasattr(value, "dict"):
        return value.dict(exclude_unset=True)
    if isinstance(value, dict):
        return dict(value)
    return dict(vars(value))


def _read_field(value: Any, field: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(field, default)
    return getattr(value, field, default)


def _credential_refs_from_existing(
    existing: DriverCard | None,
) -> dict[str, CredentialRef]:
    if existing is None:
        return {}
    return dict(existing.credentials)


def _preserve_oauth_authorization_binding(
    existing: DriverCard | None,
    endpoint: dict[str, Any],
) -> None:
    if existing is None:
        return
    alias = mcp_oauth_alias(existing)
    if alias is None:
        return
    headers = dict(endpoint.get("headers") or {})
    if any(name.lower() == "authorization" for name in headers):
        return
    existing_headers = existing.endpoint.get("headers")
    if not isinstance(existing_headers, dict):
        return
    existing_auth = next(
        (
            spec
            for name, spec in existing_headers.items()
            if name.lower() == "authorization"
        ),
        None,
    )
    if (
        isinstance(existing_auth, dict)
        and existing_auth.get("source") == "credential"
        and existing_auth.get("credential") == alias
    ):
        headers["Authorization"] = dict(existing_auth)
        endpoint["headers"] = headers
