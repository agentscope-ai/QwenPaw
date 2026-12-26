# -*- coding: utf-8 -*-
"""Bind Driver tool arguments to the trusted request identity.

``card.config["context_arguments"]`` maps a tool argument name to one request
context field, for example ``{"user_id": "user_id"}``.  The host owns every
bound argument: the model never sees it in the tool schema, and a value the
model supplies anyway is discarded.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, Literal, get_args

from .errors import ContextArgumentError

# Only identity fields that a request payload cannot override may be bound.
# See ``AgentBuilder._build_request_context``.
ContextArgumentField = Literal["user_id", "session_id", "channel", "agent_id"]
CONTEXT_ARGUMENT_FIELDS: tuple[str, ...] = get_args(ContextArgumentField)

__all__ = [
    "CONTEXT_ARGUMENT_FIELDS",
    "ContextArgumentField",
    "bind_context_arguments",
    "declared_context_arguments",
    "hide_context_arguments",
    "parse_context_arguments",
]


def parse_context_arguments(config: Mapping[str, Any]) -> dict[str, str]:
    """Return the validated bindings from a DriverCard config."""
    raw = config.get("context_arguments")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("context_arguments must be a mapping")
    for argument, field in raw.items():
        if not isinstance(argument, str) or not argument.strip():
            raise ValueError(
                "context_arguments names must be non-empty strings",
            )
        if field not in CONTEXT_ARGUMENT_FIELDS:
            raise ValueError(
                f"context_arguments.{argument} must be one of: "
                f"{', '.join(CONTEXT_ARGUMENT_FIELDS)}",
            )
    return dict(raw)


def declared_context_arguments(
    schema: Mapping[str, Any],
    bindings: Mapping[str, str],
) -> dict[str, str]:
    """Return the bindings that one tool accepts as top-level arguments."""
    properties = schema.get("properties") or {}
    return {
        argument: field
        for argument, field in bindings.items()
        if argument in properties
    }


def hide_context_arguments(
    schema: Mapping[str, Any],
    arguments: Collection[str],
) -> dict[str, Any]:
    """Copy a tool schema without the arguments the host supplies."""
    visible = dict(schema)
    visible["properties"] = {
        name: value
        for name, value in (schema.get("properties") or {}).items()
        if name not in arguments
    }
    if "required" in schema:
        visible["required"] = [
            name for name in schema["required"] if name not in arguments
        ]
    return visible


def bind_context_arguments(
    payload: Mapping[str, Any],
    bindings: Mapping[str, str],
    declared: Mapping[str, str],
    request_context: Mapping[str, Any],
) -> dict[str, Any]:
    """Replace every bound argument with its trusted request value.

    ``bindings`` covers the whole Driver, so a model value is dropped even
    when this tool does not declare the argument.  A declared argument with no
    request value is an error rather than a call without an identity.
    """
    result = {
        name: value for name, value in payload.items() if name not in bindings
    }
    for argument, field in declared.items():
        value = request_context.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ContextArgumentError(argument, field)
        result[argument] = value
    return result
