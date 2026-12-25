# -*- coding: utf-8 -*-
"""Validate and bind lifecycle-owned search contributions."""

import asyncio
import math
import re
from copy import deepcopy
from dataclasses import fields, replace

from .errors import SDKError, StaleContextError
from .resources import Registration
from .tools import ConfigField
from .web_search import WebSearchContext, WebSearchResult, WebSearchSpec


class InvalidSearchResult(SDKError):
    """The result does not match the public contract."""


def check_id(name):
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name)
        or name in {"anysearch", "tavily", "firecrawl"}
    ):
        raise SDKError("Invalid or reserved search backend ID")


def declarations(manifest):
    enabled = "web_search" in (manifest.get("sdk") or {}).get(
        "capabilities",
        [],
    )
    meta = manifest.get("meta") or {}
    if not enabled and "web_search" not in meta:
        return set()
    rows = meta.get("web_search")
    if not enabled or not isinstance(rows, list) or not rows:
        raise SDKError("Expected web_search capability and declarations")
    ids = set()
    for row in rows:
        name = row.get("id") if isinstance(row, dict) else None
        check_id(name)
        if name in ids or not isinstance(row.get("label", ""), str):
            raise SDKError("Invalid web_search declaration")
        ids.add(name)
    return ids


def validate_declarations(manifest):
    """Check the parsed entry before a frontend-only load skips register."""
    ids = declarations({"sdk": manifest.sdk, "meta": manifest.meta})
    if ids and not manifest.entry.backend:
        raise SDKError("Web search providers require entry.backend")
    return ids


def validate_manifest(context):
    entries = context._api._registry.get_web_search_backends()
    if declarations(context._api.manifest) != {
        key for key, item in entries.items() if item.context is context
    }:
        raise SDKError("Search registrations differ from manifest")


def number(value):
    return type(value) is int or (
        type(value) is float and math.isfinite(value)
    )


def valid(field, value):
    kind = field["type"]
    if kind == "number":
        return number(value) and field.get("min", value) <= value <= field.get(
            "max",
            value,
        )
    if kind == "boolean":
        return type(value) is bool
    return isinstance(value, str) and (
        kind != "select" or value in field["options"]
    )


def validate_fields(items):
    names = set()
    for item in items:
        if not isinstance(item, dict):
            raise SDKError("Invalid search field")
        name = item.get("name")
        kind = item.get("type")
        options = item.get("options")
        if (
            item.keys() - ConfigField.__annotations__.keys()
            or not isinstance(name, str)
            or not name.strip()
            or name in names
            or name in ("__proto__", "constructor", "prototype")
            or kind not in ("text", "select", "password", "number", "boolean")
            or not isinstance(item.get("required", False), bool)
            or any(
                not isinstance(item.get(k, ""), str)
                for k in ("label", "placeholder", "help")
            )
            or any(
                kind != "number" or not number(item[k])
                for k in ("min", "max")
                if k in item
            )
            or item.get("min", -math.inf) > item.get("max", math.inf)
            or ("options" in item and kind != "select")
            or (
                kind == "select"
                and (
                    not isinstance(options, list)
                    or not options
                    or not all(
                        isinstance(o, str) and o.strip() for o in options
                    )
                    or len(set(options)) != len(options)
                )
            )
            or (
                "default" in item
                and (kind == "password" or not valid(item, item["default"]))
            )
        ):
            raise SDKError("Invalid search field declaration")
        names.add(name)


class WebSearchAdapter:
    def __init__(self, context, spec):
        self.context = context
        self.spec = spec
        self.plugin_id = context.plugin_id
        self.closed = False

    @property
    def active(self):
        try:
            self.context._guard()
        except StaleContextError:
            return False
        registry = self.context._api._registry
        return (
            not self.closed
            and self.context._instance.activated
            and registry.get_web_search_backend(self.spec.id) is self
        )

    async def search(self, request, settings, workspace_id, session_id):
        if not self.active:
            raise StaleContextError("Search backend unavailable")
        deadline = asyncio.get_running_loop().time() + (
            self.spec.timeout or 30
        )
        async with (
            self.context._invocation(
                workspace_id=workspace_id,
                session_id=session_id,
                deadline=deadline,
            ) as base,
            asyncio.timeout_at(base.deadline),
        ):
            if base.deadline <= asyncio.get_running_loop().time():
                raise TimeoutError
            call = WebSearchContext(
                **{f.name: getattr(base, f.name) for f in fields(base)},
                provider_id=self.spec.id,
                settings=deepcopy(settings),
            )
            rows = await self.context._call(self.spec.search, call, request)
            if not isinstance(rows, list) or not all(
                isinstance(row, WebSearchResult)
                and all(
                    isinstance(x, str)
                    for x in (row.title, row.url, row.content)
                )
                for row in rows
            ):
                raise InvalidSearchResult("Invalid web search response")
            return rows


def register(context, spec):
    context._guard()
    context._api._guard_register()
    if not isinstance(spec, WebSearchSpec):
        raise SDKError("Expected WebSearchSpec")
    check_id(spec.id)
    if (
        spec.id not in declarations(context._api.manifest)
        or not isinstance(spec.label, str)
        or not spec.label.strip()
        or not isinstance(spec.description, str)
        or not callable(spec.search)
        or not isinstance(spec.config_fields, tuple)
        or (
            spec.timeout is not None
            and (not number(spec.timeout) or spec.timeout <= 0)
        )
    ):
        raise SDKError("Invalid search specification")
    spec = replace(spec, config_fields=deepcopy(spec.config_fields))
    validate_fields(spec.config_fields)
    adapter = WebSearchAdapter(context, spec)
    registry = context._api._registry
    registry.register_web_search_backend(spec.id, adapter)

    def release():
        adapter.closed = True
        registry.drop_web_search_backend(spec.id, adapter)

    context._api._note_runtime(f"web_search:{spec.id}", release)
    return Registration(
        release,
        owner=context.resources.owner,
        description=f"web_search:{spec.id}",
    )
