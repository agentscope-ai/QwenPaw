# -*- coding: utf-8 -*-
"""OpenAI chat model compatibility wrappers."""

from __future__ import annotations

import inspect
import json
import logging
import re
from datetime import datetime
from types import SimpleNamespace
from typing import Any, AsyncGenerator, Callable

from agentscope.message import TextBlock, ThinkingBlock, ToolCallBlock
from agentscope.model import OpenAIChatModel
from agentscope.model._model_response import ChatResponse

from openai import DefaultAsyncHttpxClient

from .adapters.usage import (
    CACHE_RESPONSE_HEADERS,
    cache_usage,
    capture_cache_headers,
)
from .completion_reason import CompletionReasonMixin

from .tool_tag_parser import (
    ParsedToolCall,
    StreamingToolCallEvent,
    StreamingToolCallParser,
)
from ..utils.tool_call_extra import (
    attach_transient_tool_call_extra,
    collect_transient_tool_call_extras,
)

logger = logging.getLogger(__name__)


def _visible_stream_text(
    events: list[StreamingToolCallEvent],
    source: str,
    candidates: list[tuple[str, ParsedToolCall]],
    first_call_position: int | None,
) -> tuple[str, int | None]:
    """Apply one stream's events: collect validated calls and return the
    text visible under the per-stream visibility rule (#9052 review).

    Only validated calls suppress text, and only within their own
    stream: arrival interleaving between the text and thinking streams
    depends on chunk boundaries, so same-stream content offsets are the
    only chunk-invariant basis for visibility. A fragment buffered
    before a same-stream call still gets delivered when it resolves
    later. The same logic drives live streaming and finalization.
    """
    delivered = ""
    for event in events:
        if event.kind == "tool_call":
            call = event.call
            if call is None:  # the parser never emits calls without one
                continue
            candidates.append((source, call))
            if (
                first_call_position is None
                or event.position < first_call_position
            ):
                first_call_position = event.position
        elif (
            first_call_position is None or event.position < first_call_position
        ):
            delivered += event.text
    return delivered, first_call_position


def _battr(block: Any, key: str, default: Any = None) -> Any:
    """Read an attribute from a dict *or* Pydantic block."""
    if isinstance(block, dict):
        return block.get(key, default)
    return getattr(block, key, default)


def _bset(block: Any, key: str, value: Any) -> None:
    """Set an attribute on a dict *or* Pydantic block."""
    if isinstance(block, dict):
        block[key] = value
    else:
        setattr(block, key, value)


def _clone_with_overrides(obj: Any, **overrides: Any) -> Any:
    """Clone a stream object into a mutable namespace with overrides."""
    data = dict(getattr(obj, "__dict__", {}))
    data.update(overrides)
    return SimpleNamespace(**data)


def _sanitize_tool_call(tool_call: Any) -> Any | None:
    """Normalize a tool call for parser safety, or drop it if unusable."""
    if not hasattr(tool_call, "index"):
        return None

    function = getattr(tool_call, "function", None)
    if function is None:
        return None

    has_name = hasattr(function, "name")
    has_arguments = hasattr(function, "arguments")

    raw_name = getattr(function, "name", "")
    if isinstance(raw_name, str):
        safe_name = raw_name
    elif raw_name is None:
        safe_name = ""
    else:
        safe_name = str(raw_name)

    raw_arguments = getattr(function, "arguments", "")
    if isinstance(raw_arguments, str):
        safe_arguments = raw_arguments
    elif raw_arguments is None:
        safe_arguments = ""
    else:
        try:
            safe_arguments = json.dumps(raw_arguments, ensure_ascii=False)
        except (TypeError, ValueError):
            safe_arguments = str(raw_arguments)

    if (
        has_name
        and has_arguments
        and isinstance(raw_name, str)
        and isinstance(
            raw_arguments,
            str,
        )
    ):
        return tool_call

    safe_function = SimpleNamespace(
        name=safe_name,
        arguments=safe_arguments,
    )
    return _clone_with_overrides(tool_call, function=safe_function)


def _sanitize_chunk(chunk: Any) -> Any:
    """Drop/normalize malformed tool-calls in a streaming chunk."""
    choices = getattr(chunk, "choices", None)
    if not choices:
        return chunk

    sanitized_choices: list[Any] = []
    changed = False

    for choice in choices:
        delta = getattr(choice, "delta", None)
        if delta is None:
            sanitized_choices.append(choice)
            continue

        raw_tool_calls = getattr(delta, "tool_calls", None)
        if not raw_tool_calls:
            sanitized_choices.append(choice)
            continue

        choice_changed = False
        sanitized_tool_calls: list[Any] = []
        for tool_call in raw_tool_calls:
            sanitized = _sanitize_tool_call(tool_call)
            if sanitized is not tool_call:
                choice_changed = True
            if sanitized is not None:
                sanitized_tool_calls.append(sanitized)

        if choice_changed:
            changed = True
            sanitized_delta = _clone_with_overrides(
                delta,
                tool_calls=sanitized_tool_calls,
            )
            sanitized_choice = _clone_with_overrides(
                choice,
                delta=sanitized_delta,
            )
            sanitized_choices.append(sanitized_choice)
            continue

        sanitized_choices.append(choice)

    if not changed:
        return chunk
    return _clone_with_overrides(chunk, choices=sanitized_choices)


def _sanitize_stream_item(item: Any) -> Any:
    """Sanitize either plain stream chunks or structured stream items."""
    if hasattr(item, "chunk"):
        chunk = item.chunk
        sanitized_chunk = _sanitize_chunk(chunk)
        if sanitized_chunk is chunk:
            return item
        return _clone_with_overrides(item, chunk=sanitized_chunk)

    return _sanitize_chunk(item)


class _SanitizedStream:
    """Proxy OpenAI async stream that sanitizes each emitted item and
    captures ``extra_content`` from tool-call chunks (used by Gemini
    thinking models to carry ``thought_signature``)."""

    def __init__(self, stream: Any):
        self._stream = stream
        self._ctx_stream: Any | None = None
        self.extra_contents: dict[str, Any] = {}
        self._tool_call_ids: dict[int, str] = {}
        self.raw_usage = None
        self.headers = getattr(
            getattr(stream, f"response", None),
            f"headers",
            {},
        )

    async def __aenter__(self) -> "_SanitizedStream":
        self._ctx_stream = await self._stream.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: Any,
        exc: Any,
        tb: Any,
    ) -> bool | None:
        return await self._stream.__aexit__(exc_type, exc, tb)

    def __aiter__(self) -> "_SanitizedStream":
        return self

    async def __anext__(self) -> Any:
        if self._ctx_stream is None:
            raise StopAsyncIteration
        item = await self._ctx_stream.__anext__()
        raw_usage = getattr(getattr(item, f"chunk", item), f"usage", None)
        if raw_usage is not None:
            self.raw_usage = raw_usage
        self._capture_extra_content(item)
        return _sanitize_stream_item(item)

    def _capture_extra_content(self, item: Any) -> None:
        """Store ``extra_content`` keyed by tool-call id."""
        chunk = getattr(item, "chunk", item)
        choices = getattr(chunk, "choices", None) or []
        for choice in choices:
            delta = getattr(choice, "delta", None)
            if not delta:
                continue
            for tc in getattr(delta, "tool_calls", None) or []:
                tc_id = getattr(tc, "id", None)
                index = getattr(tc, "index", None)
                if tc_id and isinstance(index, int):
                    self._tool_call_ids[index] = tc_id
                elif not tc_id and isinstance(index, int):
                    tc_id = self._tool_call_ids.get(index)
                if not tc_id:
                    continue
                extra = getattr(tc, "extra_content", None)
                if extra is None:
                    model_extra = getattr(tc, "model_extra", None)
                    if isinstance(model_extra, dict):
                        extra = model_extra.get("extra_content")
                if extra:
                    self.extra_contents[tc_id] = extra


# JSON Schema keywords whose value is itself a schema.
_SINGLE_SCHEMA_KEYWORDS = frozenset(
    {
        "items",
        "additionalProperties",
        "additionalItems",
        "unevaluatedProperties",
        "unevaluatedItems",
        "contains",
        "propertyNames",
        "not",
        "if",
        "then",
        "else",
        "contentSchema",
    },
)
# Keywords whose value is an array of schemas.
_ARRAY_SCHEMA_KEYWORDS = frozenset(
    {"allOf", "anyOf", "oneOf", "prefixItems"},
)
# Keywords whose ``false`` value is the keyword's own native spelling rather
# than a standalone boolean schema.  ``false`` is the form OpenAI strict-mode
# tool definitions require and that compatible servers accept, while
# ``{"not": {}}`` is rejected or silently ignored by several of them.  Only
# ``false`` is preserved: ``true`` keeps its previous treatment, so the wire
# format changes no further than the compatibility bug requires.
_PRESERVED_FALSE_SCHEMA_KEYWORDS = frozenset(
    {
        "additionalProperties",
        "additionalItems",
        "unevaluatedProperties",
        "unevaluatedItems",
    },
)
# Keywords whose value is an object whose values are schemas.
_MAP_SCHEMA_KEYWORDS = frozenset(
    {
        "properties",
        "patternProperties",
        "$defs",
        "definitions",
        "dependentSchemas",
    },
)


def _walk_schema(
    schema: dict[str, Any],
    transform: Callable[[Any], Any],
    *,
    dependency_schema_types: tuple[type, ...] = (dict,),
    preserve_false_keywords: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Walk known JSON Schema child positions using *transform*.

    *preserve_false_keywords* is opt-in so the traversal contract stays
    unchanged for the other sanitizers that share this walker.
    """
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key in preserve_false_keywords and value is False:
            # Keep the keyword's native boolean spelling instead of
            # expanding it into a nested ``not`` schema.
            result[key] = False
        elif key in _SINGLE_SCHEMA_KEYWORDS:
            if key == "items" and isinstance(value, list):
                result[key] = [transform(item) for item in value]
            else:
                result[key] = transform(value)
        elif key in _ARRAY_SCHEMA_KEYWORDS:
            if isinstance(value, list):
                result[key] = [transform(item) for item in value]
            else:
                result[key] = value
        elif key in _MAP_SCHEMA_KEYWORDS:
            if isinstance(value, dict):
                result[key] = {
                    item_key: transform(item_value)
                    for item_key, item_value in value.items()
                }
            else:
                result[key] = value
        elif key == "dependencies" and isinstance(value, dict):
            # draft-07: value per key may be a schema or a string array.
            result[key] = {
                item_key: (
                    transform(item_value)
                    if isinstance(item_value, dependency_schema_types)
                    else item_value
                )
                for item_key, item_value in value.items()
            }
        else:
            result[key] = value
    return result


def _strip_boolean_schema_special_cases(schema: Any) -> Any:
    if not isinstance(schema, dict):
        return schema
    return {
        key: value
        for key, value in schema.items()
        if not (
            (key == "additionalProperties" and value is True)
            or (key == "required" and isinstance(value, bool))
        )
    }


# pylint: disable=too-many-branches
def _sanitize_boolean_schemas(schema: Any) -> Any:
    """Position-aware sanitizer for boolean JSON Schema values.

    JSON Schema uses booleans in two distinct ways:

    1. **Boolean schemas** — at a position where a schema is expected,
       ``true`` means "accept anything" and ``false`` means "reject
       everything".  Legal per spec but rejected by strict LLM providers
       (DeepSeek V4, OpenAI) that require an object schema.  We convert::

           true  → {}
           false → {"not": {}}

    2. **Boolean-valued keywords** — annotations like ``nullable``,
       ``deprecated``, ``readOnly``, ``writeOnly``, ``uniqueItems``,
       draft-04 ``exclusiveMinimum`` / ``exclusiveMaximum``.  These MUST
       remain booleans; providers validate them as ``type: boolean``.

    This walker recurses only into known schema-positions, so boolean
    annotations on ordinary keywords pass through unchanged.

    Special-cases retained:
    - ``additionalProperties: true``  → removed (JSON Schema default;
      explicit form rejected by some strict validators).
    - ``additionalProperties`` / ``additionalItems`` /
      ``unevaluatedProperties`` / ``unevaluatedItems`` with value
      ``false`` → kept as-is.  ``false`` is the native keyword spelling
      used by OpenAI strict-mode tool schemas; compatible servers that do
      not implement ``not`` treat ``{"not": {}}`` as an opaque schema and
      drop the surrounding ``properties`` map, so the model sees a
      zero-parameter function.  ``true`` keeps its previous treatment (an
      empty schema, or removal for ``additionalProperties``).
    - ``required: <bool>`` inside a property definition → removed
      (malformed; real JSON Schema uses ``required: ["field"]`` on the
      parent object).
    """
    if schema is True:
        return {}
    if schema is False:
        return {"not": {}}
    if not isinstance(schema, dict):
        return schema
    return _walk_schema(
        _strip_boolean_schema_special_cases(schema),
        _sanitize_boolean_schemas,
        dependency_schema_types=(dict, bool),
        preserve_false_keywords=_PRESERVED_FALSE_SCHEMA_KEYWORDS,
    )


def _is_null_schema(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    node_type = schema.get("type")
    if node_type == "null":
        return True
    return isinstance(node_type, list) and set(node_type) == {"null"}


def _ensure_object_type_for_untyped_schema(
    schema: dict[str, Any],
) -> dict[str, Any]:
    """Give a permissive nullable fallback an explicit provider type."""
    if "type" not in schema and not any(
        key in schema
        for key in (
            "$ref",
            "allOf",
            "anyOf",
            "oneOf",
            "not",
            "enum",
            "const",
        )
    ):
        return {**schema, "type": "object"}
    return schema


def _normalize_nullable_type(schema: dict[str, Any]) -> dict[str, Any]:
    node_type = schema.get("type")
    if node_type == "null":
        return {**schema, "type": "object"}
    if not isinstance(node_type, list) or "null" not in node_type:
        return schema

    non_null_types = [value for value in node_type if value != "null"]
    if not non_null_types:
        return {**schema, "type": "object"}
    if len(non_null_types) == 1:
        return {**schema, "type": non_null_types[0]}
    return {**schema, "type": non_null_types}


# pylint: disable=too-many-branches
def _sanitize_nullable_schemas(schema: Any) -> Any:
    """Remove JSON Schema ``null`` types from provider tool schemas.

    OpenAI-compatible relays that route to Gemini-style backends often reject
    functionDeclaration schemas containing nullable branches such as
    ``anyOf: [{"type": "string"}, {"type": "null"}]``.  Tool parameters are
    still optional via ``required`` and ``default: null``, so the provider
    schema can safely expose only the non-null branch.
    """
    if isinstance(schema, list):
        return [_sanitize_nullable_schemas(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    node = dict(schema)

    for key in ("anyOf", "oneOf"):
        variants = node.get(key)
        if not isinstance(variants, list):
            continue

        non_null_variants = [
            variant for variant in variants if not _is_null_schema(variant)
        ]
        if len(non_null_variants) == len(variants):
            continue

        if len(non_null_variants) == 1:
            branch = _sanitize_nullable_schemas(non_null_variants[0])
            if not isinstance(branch, dict):
                branch = {}
            siblings = {
                sibling_key: sibling_value
                for sibling_key, sibling_value in node.items()
                if sibling_key != key
            }
            sanitized_siblings = _sanitize_nullable_schemas(siblings)
            merged = dict(branch)
            if isinstance(sanitized_siblings, dict):
                for sibling_key, sibling_value in sanitized_siblings.items():
                    merged.setdefault(sibling_key, sibling_value)
            return _ensure_object_type_for_untyped_schema(
                _normalize_nullable_type(merged),
            )

        if non_null_variants:
            node[key] = non_null_variants
        else:
            node.pop(key, None)
            node = _ensure_object_type_for_untyped_schema(node)

    return _normalize_nullable_type(
        _walk_schema(node, _sanitize_nullable_schemas),
    )


def _collect_defs(schema: dict[str, Any]) -> dict[str, Any]:
    """Collect all named type definitions from a JSON Schema root.

    Supports both ``$defs`` (JSON Schema draft-2019+) and the legacy
    ``definitions`` keyword (draft-04/06/07).
    """
    defs: dict[str, Any] = {}
    if isinstance(schema.get("$defs"), dict):
        defs.update(schema["$defs"])
    if isinstance(schema.get("definitions"), dict):
        defs.update(schema["definitions"])
    return defs


def _resolve_local_ref(
    ref: str,
    defs: dict[str, Any],
) -> Any | None:
    """Resolve a local ``$ref`` of the form ``#/$defs/Name``.

    Returns the referenced schema dict, or ``None`` if *ref* is not a
    resolvable local reference.
    """
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    parts = ref[2:].split("/")
    if len(parts) == 2 and parts[0] in ("$defs", "definitions"):
        return defs.get(parts[1])
    return None


def _inline_schema_refs(
    node: Any,
    defs: dict[str, Any],
    _resolving: frozenset,
) -> Any:
    """Recursively inline ``$ref`` nodes using the provided *defs* mapping.

    Inner recursive worker for :func:`_expand_schema_refs`.
    """
    if isinstance(node, list):
        return [_inline_schema_refs(item, defs, _resolving) for item in node]
    if not isinstance(node, dict):
        return node

    ref = node.get("$ref")
    if isinstance(ref, str):
        if ref in _resolving:
            # Circular reference — break the cycle with an empty schema.
            return {}
        resolved = _resolve_local_ref(ref, defs)
        if resolved is not None:
            # Merge any sibling annotations (e.g. description) into the
            # resolved schema, then recurse to handle nested refs.
            siblings = {k: v for k, v in node.items() if k != "$ref"}
            merged = {**resolved, **siblings}
            return _inline_schema_refs(merged, defs, _resolving | {ref})
        # External or unresolvable $ref — fall through and keep as-is.

    # Recurse into all values; drop $defs / definitions from the output
    # because all references have been resolved inline.
    result: dict[str, Any] = {}
    for key, value in node.items():
        if key in ("$defs", "definitions"):
            continue
        result[key] = _inline_schema_refs(value, defs, _resolving)
    return result


def _expand_schema_refs(schema: Any) -> Any:
    """Inline all local ``$ref`` references in a JSON Schema.

    Some models (e.g. GLM-5.x via OpenCode Go) cannot process ``$ref`` /
    ``$defs`` patterns in tool parameter schemas.  When Pydantic generates
    schemas for complex nested types it emits a ``$defs`` block and refers to
    it with ``{"$ref": "#/$defs/TypeName"}``.  This function resolves every
    such reference by substituting the full definition inline, then drops the
    ``$defs`` / ``definitions`` sections so the output is a flat, self-
    contained schema that all providers can consume.

    Circular references are detected and replaced with an empty schema
    ``{}`` to avoid infinite recursion.

    Only local references of the form ``#/$defs/<name>`` or
    ``#/definitions/<name>`` are expanded; external ``$ref`` URLs are left
    unchanged.
    """
    if not isinstance(schema, dict):
        return schema
    defs = _collect_defs(schema)
    if not defs:
        # Fast-path: nothing to expand.
        return schema
    return _inline_schema_refs(schema, defs, frozenset())


# ECMA-262 regex shorthands → GBNF-safe character classes.
# JSON Schema ``pattern`` uses ECMA-262 regex where these are
# exact equivalences (no Unicode-extended digits/words).
# Backends like llama.cpp convert schemas to GBNF grammar
# which only recognises ``[0-9]``-style classes, not ``\d``.
_REGEX_SHORTHAND_MAP: dict[str, str] = {
    r"\d": "[0-9]",
    r"\D": "[^0-9]",
    r"\w": "[a-zA-Z0-9_]",
    r"\W": "[^a-zA-Z0-9_]",
    r"\s": r"[\t\n\r\f\v ]",
    r"\S": r"[^\t\n\r\f\v ]",
}

_SHORTHAND_RE = re.compile(r"\\[dDwWsS]")


def _expand_regex_shorthands(pattern: str) -> str:
    """Replace ECMA-262 regex shorthands with character classes.

    ``\\d`` → ``[0-9]`` etc.  This is a lossless, semantically
    equivalent transformation in every regex engine.
    """
    return _SHORTHAND_RE.sub(
        lambda m: _REGEX_SHORTHAND_MAP[m.group()],
        pattern,
    )


def _expand_pattern_fields(schema: Any) -> Any:
    """Recursively expand regex shorthands in ``pattern`` fields."""
    if isinstance(schema, list):
        return [_expand_pattern_fields(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "pattern" and isinstance(value, str):
            result[key] = _expand_regex_shorthands(value)
        else:
            result[key] = _expand_pattern_fields(value)
    return result


def _map_tool_parameters(
    tools: list[dict[str, Any]],
    transform: Callable[[dict[str, Any]], Any],
) -> list[dict[str, Any]]:
    """Apply *transform* to each tool's ``function.parameters`` object."""
    sanitized = []
    for tool in tools:
        if not isinstance(tool, dict):
            sanitized.append(tool)
            continue
        func = tool.get("function")
        if not isinstance(func, dict):
            sanitized.append(tool)
            continue
        params = func.get("parameters")
        if not isinstance(params, dict):
            sanitized.append(tool)
            continue
        sanitized.append(
            {
                **tool,
                "function": {**func, "parameters": transform(params)},
            },
        )
    return sanitized


def _sanitize_nullable_tool_schemas(
    tools: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Normalize nullable / empty tool-parameter branches only.

    Unlike :func:`_sanitize_tool_schemas`, this pass does not inline
    ``$ref`` / ``$defs``, rewrite boolean schemas, or expand regex
    shorthands.  Use it on providers that only reject ``Optional`` unions.
    """
    return _map_tool_parameters(tools, _sanitize_nullable_schemas)


def _apply_openai_compat_schema_passes(params: dict[str, Any]) -> Any:
    return _expand_pattern_fields(
        _sanitize_nullable_schemas(
            _sanitize_boolean_schemas(
                _expand_schema_refs(params),
            ),
        ),
    )


def _sanitize_tool_schemas(
    tools: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Sanitize tool function schemas to be compatible with strict providers.

    Applies four passes over each tool's ``parameters`` schema:

    1. **$ref / $defs expansion** — inlines all local ``$ref`` references so
       that models which do not support ``$defs`` (e.g. GLM-5.x) receive a
       flat, self-contained schema.
    2. **Boolean schema sanitization** — replaces boolean JSON Schema values
       (``true`` / ``false``) that strict providers like DeepSeek V4 reject.
    3. **Nullable schema sanitization** — removes JSON Schema ``null`` type
       branches that OpenAI-compatible relays to Gemini-style providers reject
       in function declarations.
    4. **Pattern shorthand expansion** — converts ECMA-262 regex shorthands
       (``\\d``, ``\\w``, ``\\s``, etc.) in ``pattern`` fields to character
       classes (``[0-9]``, ``[a-zA-Z0-9_]``, etc.).  llama.cpp's GBNF grammar
       parser does not support these escape sequences (#6201).
    """
    return _map_tool_parameters(tools, _apply_openai_compat_schema_passes)


class OpenAIChatModelCompat(CompletionReasonMixin, OpenAIChatModel):
    """OpenAIChatModel with robust parsing for malformed tool-call chunks
    and transparent ``extra_content`` (Gemini thought_signature) relay.

    Accepts extra constructor kwargs that ``OpenAIChatModel`` does not:

    * ``provider_id`` — canonical QwenPaw provider identity used to scope
      persisted tool-call metadata.
    * ``default_headers`` — injected as ``extra_headers`` on every API call
      (used for DashScope tracking headers, etc.).
    * ``extra_generate_kwargs`` — merged into every ``_call_api`` invocation
      (provider-level ``generate_kwargs`` that don't map to ``Parameters``).
    * ``disable_thinking_kwargs`` — model-declared wire parameters used to
      translate the internal ``disable_thinking`` request flag.
    """

    def __init__(
        self,
        *,
        provider_id: str | None = None,
        default_headers: dict[str, str] | None = None,
        extra_generate_kwargs: dict[str, Any] | None = None,
        disable_thinking_kwargs: dict[str, Any] | None = None,
        output_token_param: str = "max_tokens",
        usage_guard: Callable[[], None] | None = None,
        request_policy: Callable | None = None,
        capture_cache_status: bool = False,
        **kwargs: Any,
    ) -> None:
        if capture_cache_status:
            client_kwargs = dict(kwargs.get(f"client_kwargs") or {})
            client = client_kwargs.get(f"http_client")
            if client is None:
                client = DefaultAsyncHttpxClient()
                client_kwargs[f"http_client"] = client
            client.event_hooks.setdefault(f"response", []).append(
                capture_cache_headers,
            )
            kwargs[f"client_kwargs"] = client_kwargs
        self._default_headers = default_headers
        self._extra_generate_kwargs = extra_generate_kwargs or {}
        self._disable_thinking_kwargs = disable_thinking_kwargs or {}
        self._output_token_param = output_token_param
        self._usage_guard = usage_guard
        self._request_policy = request_policy
        super().__init__(**kwargs)
        credential_id = str(getattr(self.credential, "id", "") or "")
        credential_provider_id = credential_id.removeprefix("qwenpaw-")
        if (
            provider_id
            and credential_provider_id
            and provider_id != credential_provider_id
        ):
            logger.warning(
                "Explicit provider id %r differs from credential-derived "
                "id %r; using the explicit id for tool-call metadata.",
                provider_id,
                credential_provider_id,
            )
        self._qwenpaw_provider_id = provider_id or credential_provider_id

    @property
    def qwenpaw_provider_id(self) -> str:
        """Canonical provider ID used for provider-scoped metadata."""
        return self._qwenpaw_provider_id

    def bind_qwenpaw_provider_id(self, provider_id: str) -> None:
        """Bind the provider identity resolved by ``ProviderManager``.

        Credential-derived IDs are only a fallback for models constructed
        outside QwenPaw's factory.  Inside the factory, the resolved provider
        instance is authoritative for metadata, accounting, and retry keys.
        """
        if not provider_id:
            raise ValueError("provider_id must not be empty")
        self._qwenpaw_provider_id = provider_id

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        try:
            from ..observability.langfuse import (
                current_generation_kwargs,
            )
        except ImportError:
            pass
        else:
            try:
                langfuse_kwargs = current_generation_kwargs(self.model)
                if langfuse_kwargs:
                    kwargs = {**langfuse_kwargs, **kwargs}
            except Exception:
                logger.debug(
                    "langfuse generation kwargs failed",
                    exc_info=True,
                )
        response = await super().__call__(*args, **kwargs)
        if not inspect.isasyncgen(response):
            return response
        return self._relay_stream_tool_call_extras(response)

    async def _relay_stream_tool_call_extras(
        self,
        response: AsyncGenerator[ChatResponse, None],
    ) -> AsyncGenerator[ChatResponse, None]:
        """Carry delta-only tool metadata onto the accumulated response.

        AgentScope copies ``model_extra`` while merging an existing
        ``ToolCallBlock``, but QwenPaw's transient attribute intentionally is
        not a Pydantic field. Keep a sidecar local to this model call and
        reattach its records to the final accumulated response.
        """
        extras: dict[str, dict[str, Any]] = {}
        try:
            async for chunk in response:
                extras.update(
                    collect_transient_tool_call_extras(chunk.content),
                )
                if chunk.is_last and extras:
                    for block in chunk.content:
                        tool_id = _battr(block, "id")
                        record = extras.get(tool_id)
                        if not record:
                            continue
                        attach_transient_tool_call_extra(
                            block,
                            provider_id=str(record.get("provider_id") or ""),
                            extra_content=record["extra_content"],
                        )
                yield chunk
        finally:
            await response.aclose()

    async def _call_api(
        self,
        model_name: str,
        messages: Any,
        tools: list[dict] | None = None,
        tool_choice: Any | None = None,
        **generate_kwargs: Any,
    ) -> Any:
        if self._usage_guard is not None:
            self._usage_guard()
        # Explicit max_completion_tokens is authoritative: deployment aliases
        # may not reveal the model family. Normalize both sources to the same
        # key so a per-call summary cap still overrides the configured cap.
        output_token_param = self._output_token_param
        if (
            self._extra_generate_kwargs.get("max_completion_tokens")
            is not None
            or generate_kwargs.get("max_completion_tokens") is not None
        ):
            output_token_param = "max_completion_tokens"
        merged = {
            **self._normalize_output_token_kwargs(
                self._extra_generate_kwargs,
                output_token_param,
            ),
            **self._normalize_output_token_kwargs(
                generate_kwargs,
                output_token_param,
            ),
        }
        if self._request_policy is not None:
            merged = self._request_policy(model_name, f"chat", merged)
        self._consume_disable_thinking(merged)
        if self._default_headers:
            existing = merged.get("extra_headers") or {}
            merged["extra_headers"] = {**self._default_headers, **existing}
        token = CACHE_RESPONSE_HEADERS.set({})
        try:
            return await super()._call_api(
                model_name,
                messages,
                tools,
                tool_choice,
                **merged,
            )
        finally:
            CACHE_RESPONSE_HEADERS.reset(token)

    @staticmethod
    def _normalize_output_token_kwargs(
        kwargs: dict,
        output_token_param: str,
    ) -> dict:
        """Keep one output cap using the resolved request parameter."""
        normalized = dict(kwargs)
        alternate = (
            "max_completion_tokens"
            if output_token_param == "max_tokens"
            else "max_tokens"
        )
        limit = normalized.pop(alternate, None)
        if limit is not None:
            normalized.setdefault(output_token_param, limit)
        return normalized

    def _consume_disable_thinking(self, call_kwargs: dict) -> None:
        """Translate the neutral ``disable_thinking`` flag into OpenAI-compat
        wire params declared for this model, merging into *call_kwargs* in
        place.

        An unknown model control intentionally adds no wire parameter.  A
        compatibility endpoint may reject a parameter from another dialect,
        so sending both known disable shapes is not a safe fallback.
        """
        if not call_kwargs.pop("disable_thinking", False):
            return
        translated = dict(self._disable_thinking_kwargs)
        # This is an internal signal, never an OpenAI SDK parameter.  Keep
        # the boundary defensive even if a provider supplies it by mistake.
        translated.pop("disable_thinking", None)
        translated_body = translated.pop("extra_body", None)
        call_kwargs.update(translated)
        if not translated_body:
            return
        body = dict(getattr(self, "extra_body", None) or {})
        body.update(call_kwargs.get("extra_body") or {})
        body.update(translated_body)
        call_kwargs["extra_body"] = body

    def _format_tools(
        self,
        tools: list[dict] | None,
        tool_choice: Any | None,
    ) -> tuple[list[dict] | None, Any]:
        """Sanitize boolean sub-schemas before forwarding to base.

        Some MCP servers declare parameters using JSON Schema boolean values
        (e.g. ``additionalProperties: true``, ``items: true``) which are valid
        per spec but rejected by strict providers such as DeepSeek V4.
        """
        if tools:
            tools = _sanitize_tool_schemas(tools)
        return super()._format_tools(tools, tool_choice)

    def _parse_completion_response(
        self,
        start_datetime,
        response,
        audio_format=f"wav",
    ):
        """Preserve cache counters omitted by the base SDK parser."""
        parsed = super()._parse_completion_response(
            start_datetime,
            response,
            audio_format,
        )
        cache_usage(
            parsed.usage,
            getattr(response, f"usage", None),
            CACHE_RESPONSE_HEADERS.get(),
        )
        return parsed

    # pylint: disable=too-many-branches, too-many-statements
    async def _parse_stream_response(
        self,
        start_datetime: datetime,
        response: Any,
    ) -> AsyncGenerator[ChatResponse, None]:
        sanitized_response = _SanitizedStream(response)
        next_think_tool_call_id = 0
        next_text_tool_call_id = 0
        # Streaming markup recovery state (#9004): a <tool_call> block can
        # split across any number of deltas, so text and thinking blocks
        # feed stateful parsers whose confirmed text streams through and
        # whose completed call bodies buffer for a response-level commit.
        # Recovered candidates commit on the final chunk only, and only
        # when the provider never emitted native tool calls, so a markup
        # tail after a native call cannot duplicate it. An unterminated
        # call is dropped — incomplete calls must not execute.
        # Each parser records stream-local content offsets: arrival
        # interleaving between the streams depends on chunk boundaries,
        # so visibility is decided per stream (#9052 review).
        text_parser = StreamingToolCallParser()
        think_parser = StreamingToolCallParser()
        # Validated calls pooled for commit; per-stream first-call
        # positions decide that stream's text visibility. Only validated
        # calls suppress text, so an invalid block neither executes nor
        # hides the reply around it.
        candidates: list[tuple[str, ParsedToolCall]] = []
        text_first_call_position: int | None = None
        think_first_call_position: int | None = None
        native_seen = False
        # Original identity for synthetic chunks (#9052 review): the base
        # stream accumulator adopts every non-last chunk's id, so a fresh
        # id on a synthesized chunk would overwrite the real response id;
        # finalize blocks reuse the source block ids so accumulation
        # appends the held tails to the original blocks.
        last_response_id: str | None = None
        last_thinking_block_id: str | None = None
        last_text_block_id: str | None = None

        async for parsed in super()._parse_stream_response(
            start_datetime=start_datetime,
            response=sanitized_response,
        ):
            cache_usage(
                parsed.usage,
                sanitized_response.raw_usage,
                sanitized_response.headers,
            )
            # Filter out malformed tool_use blocks (null id or empty name)
            # emitted by some OpenAI-compatible models, to prevent bad entries
            # from being persisted into session history (issue #4185).
            _tool_types = ("tool_use", "tool_call")

            parsed.content = [
                b
                for b in parsed.content
                if not (
                    (
                        b.get("type")
                        if isinstance(b, dict)
                        else getattr(b, "type", None)
                    )
                    in _tool_types
                    and (
                        not isinstance(
                            (
                                b.get("id")
                                if isinstance(b, dict)
                                else getattr(b, "id", None)
                            ),
                            str,
                        )
                        or not (
                            b.get("name")
                            if isinstance(b, dict)
                            else getattr(b, "name", None)
                        )
                    )
                )
            ]

            if sanitized_response.extra_contents:
                for block in parsed.content:
                    btype = (
                        block.get("type")
                        if isinstance(block, dict)
                        else getattr(block, "type", None)
                    )
                    if btype not in _tool_types:
                        continue
                    tool_id = (
                        block.get("id")
                        if isinstance(block, dict)
                        else getattr(block, "id", None)
                    )
                    if not isinstance(tool_id, str):
                        continue
                    ec = sanitized_response.extra_contents.get(tool_id)
                    if ec:
                        attach_transient_tool_call_extra(
                            block,
                            provider_id=self._qwenpaw_provider_id,
                            extra_content=ec,
                        )

            has_tool_use = any(
                (
                    b.get("type")
                    if isinstance(b, dict)
                    else getattr(b, "type", None)
                )
                in _tool_types
                for b in parsed.content
            )

            # Response-level arbitration state (#9004): markup candidates
            # buffer across deltas and commit only on the final chunk, and
            # only when the provider never signalled native tool calls.
            # ``text_parser`` / ``think_parser`` are streaming state
            # machines that hold partial markup tails between deltas.
            last_response_id = getattr(parsed, "id", None) or last_response_id
            native_seen = native_seen or has_tool_use
            new_content: list | None = None

            for i, block in enumerate(parsed.content):
                btype = _battr(block, "type")
                if btype == "thinking":
                    last_thinking_block_id = (
                        getattr(block, "id", None) or last_thinking_block_id
                    )
                    events = think_parser.feed(
                        _battr(block, "thinking") or "",
                    )
                    (
                        delivered,
                        think_first_call_position,
                    ) = _visible_stream_text(
                        events,
                        "thinking",
                        candidates,
                        think_first_call_position,
                    )
                    _bset(block, "thinking", delivered)
                elif btype == "text":
                    last_text_block_id = (
                        getattr(block, "id", None) or last_text_block_id
                    )
                    text = _battr(block, "text") or ""
                    events = text_parser.feed(text)
                    (
                        delivered,
                        text_first_call_position,
                    ) = _visible_stream_text(
                        events,
                        "text",
                        candidates,
                        text_first_call_position,
                    )
                    _bset(block, "text", delivered)
                    # Text delivered after a recovered call stays
                    # suppressed, so a fully suppressed block disappears.
                    if not delivered:
                        if new_content is None:
                            new_content = list(parsed.content)
                        new_content[i] = None  # type: ignore[index]

            if new_content is not None:
                parsed.content = [b for b in new_content if b is not None]

            yield parsed

        # The stream is complete. Finalization follows the same delivery
        # rules as live streaming (#9052 review): held text resolves with
        # its original arrival position, so a fragment buffered before a
        # call is still delivered. Recovered candidates commit in
        # completion order — but only when the provider never emitted a
        # native tool call, so a markup tail after a native call cannot
        # duplicate it. Unterminated calls were never emitted. Synthetic
        # chunks reuse the original response id: the base stream
        # accumulator adopts every non-last chunk's id, so a fresh id here
        # would overwrite the real response id.
        think_tail, think_first_call_position = _visible_stream_text(
            think_parser.finalize(),
            "thinking",
            candidates,
            think_first_call_position,
        )
        text_tail, text_first_call_position = _visible_stream_text(
            text_parser.finalize(),
            "text",
            candidates,
            text_first_call_position,
        )
        if not native_seen:
            # Commit in content order, which is chunk-invariant where
            # arrival order is not: reasoning-phase (thinking) calls
            # precede reply-phase (text) calls, each in stream order.
            candidates.sort(key=lambda item: 0 if item[0] == "thinking" else 1)
            recovered_tool_calls: list[ToolCallBlock] = []
            for source, parsed_call in candidates:
                if source == "thinking":
                    call_id = f"think_call_{next_think_tool_call_id}"
                    next_think_tool_call_id += 1
                else:
                    call_id = f"text_call_{next_text_tool_call_id}"
                    next_text_tool_call_id += 1
                recovered_tool_calls.append(
                    ToolCallBlock(
                        id=call_id,
                        name=parsed_call.name,
                        input=parsed_call.raw_arguments,
                    ),
                )
            if recovered_tool_calls:
                recovered_response = ChatResponse(
                    content=recovered_tool_calls,
                    is_last=False,
                )
                if last_response_id:
                    recovered_response.id = last_response_id
                yield recovered_response
        # Deliver each parser's held tail as its own block of the original
        # content type (#9052 review): a thinking tail stays a thinking
        # block instead of being merged into the user-visible reply, and
        # reusing the source block id makes AgentScope accumulation append
        # the tail to the block it was held from.
        finalize_blocks: list[TextBlock | ThinkingBlock] = []
        if think_tail:
            think_tail_block = ThinkingBlock(thinking=think_tail)
            if last_thinking_block_id:
                think_tail_block.id = last_thinking_block_id
            finalize_blocks.append(think_tail_block)
        if text_tail:
            text_tail_block = TextBlock(text=text_tail)
            if last_text_block_id:
                text_tail_block.id = last_text_block_id
            finalize_blocks.append(text_tail_block)
        if finalize_blocks:
            finalize_response = ChatResponse(
                content=finalize_blocks,
                is_last=False,
            )
            if last_response_id:
                finalize_response.id = last_response_id
            yield finalize_response
