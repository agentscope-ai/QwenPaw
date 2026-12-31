# -*- coding: utf-8 -*-
"""Manage event subscriptions in the calling conversation."""

from __future__ import annotations

from typing import Literal

from agentscope.tool import ToolChunk
from pydantic import ValidationError

from ...runtime.tool_registry import tool_descriptor
from .agent_management import _tool_text_response


@tool_descriptor(
    async_execution=True,
    tool_type="internal",
    requires_features=("session.subscriptions",),
    policy_name="ManageSubscriptions",
    ui_description="Manage subscriptions for this conversation",
    ui_icon="🔔",
)
async def manage_subscriptions(
    action: Literal["sources", "list", "subscribe", "update", "unsubscribe"],
    source: str = "",
    topic: str = "",
    parameters: dict | None = None,
    match: dict | None = None,
    target: Literal["session", "inbox"] | None = None,
    mode: Literal["inject", "follow_up"] | None = None,
    lifetime: dict | None = None,
    subscription_id: str = "",
) -> ToolChunk:
    """Manage this chat's event streams.

    Args:
        action: Discover sources, list rules, subscribe, edit or unsubscribe.
        source: Producer ID from sources.
        topic: Event name, or a keyword when finding sources.
        parameters: Producer inputs.
        match: Exact field values.
        target: Session by default, inbox for receipt only.
        mode: Inherit the stream default, inject context or request follow_up.
        lifetime: Optional once and expires_at (Unix seconds).
        subscription_id: ID from the event, creation or list.
    """
    try:
        result = await _manage(
            action,
            subscription_id,
            source=source,
            topic=topic,
            parameters=parameters,
            match=match,
            target=target,
            mode=mode,
            lifetime=lifetime,
        )
        return _tool_text_response(result)
    except ValidationError as exc:
        error = exc.errors(include_input=False)[0]
        field = ".".join(map(str, error["loc"])) or "subscription"
        return _tool_text_response(f"ERROR: {field}: {error['msg']}")
    except ValueError as exc:
        return _tool_text_response(f"ERROR: {exc}")


def _fields(schema):
    """Describe top-level inputs without repeating the validation schema."""
    if not isinstance(schema, dict):
        return
    required = schema.get("required", ())
    props = schema.get("properties", {})
    for name in dict.fromkeys([*required, *props]):
        field = props.get(name)
        field = field if isinstance(field, dict) else {}
        choices = field.get("enum", ())
        kind = "/".join(map(str, choices)) or field.get("type", "")
        if isinstance(kind, list):
            kind = "/".join(kind)
        yield name + ("" if name in required else "?") + (
            f":{kind}" if kind else ""
        )


def _sources(entries, source, topic):
    lines = []
    for entry in entries:
        if source and source != entry["source"]:
            continue
        title = f"{entry['source']} {entry['topic']} {entry['mode']}"
        description = entry["description"]
        keywords = f"{entry['topic']} {description}"
        if topic and topic.casefold() not in keywords.casefold():
            continue
        parts = [title]
        if description:
            parts.append(description)
        for label, key in (
            ("parameters", "parameters_schema"),
            ("match", "schema"),
        ):
            names = ", ".join(_fields(entry.get(key, {})))
            if names:
                parts.append(f"{label} {names}")
        lines.append(" | ".join(parts))
    return "\n".join(lines) or "No matching sources"


def _rule(rule):
    parts = [
        rule["id"],
        rule["source"],
        rule["topic"],
        rule["mode"] or rule["target"],
        rule["status"],
    ]
    for key in ("parameters", "match"):
        if rule[key]:
            parts.append(
                key
                + " "
                + ", ".join(f"{k}={v}" for k, v in rule[key].items()),
            )
    if rule["once"]:
        parts.append("once")
    if rule["expires_at"]:
        parts.append(f"expires_at={rule['expires_at']}")
    return " | ".join(parts)


async def _manage(action, subscription_id, lifetime=None, **fields):
    """Resolve the calling conversation from the run."""
    from ...app.sessions.runtime import require_tool_run
    from ...app.subscription_store import SubscriptionSpec

    run = require_tool_run()
    workspace = run.request.owner
    chat = await _conversation(run)
    service = workspace.app_services.events
    if action == "sources":
        return _sources(service.sources(), fields["source"], fields["topic"])
    if action == "list":
        rules = await service.list_subscriptions(workspace, chat)
        return "\n".join(map(_rule, rules)) or "No subscriptions"
    if action == "unsubscribe":
        removed = await service.unsubscribe(workspace, chat, subscription_id)
        return "Unsubscribed" if removed else "Subscription not found"
    if action not in ("subscribe", "update"):
        raise ValueError("Unknown subscription action")

    fields = {k: v for k, v in fields.items() if v is not None and v != ""}
    if lifetime is not None:
        if not isinstance(lifetime, dict) or lifetime.keys() - {
            "once",
            "expires_at",
        }:
            raise ValueError("Unknown lifetime option")
        fields.update(lifetime or {"once": False, "expires_at": None})

    if action == "update":
        await service.update(
            workspace,
            chat,
            subscription_id,
            fields,
        )
        return "Updated"
    rule = await service.subscribe(
        workspace,
        chat,
        SubscriptionSpec(**fields),
    )
    return rule["id"]


async def _conversation(run):
    from ...app.agent_context import get_current_task_id

    work = run.request
    if work.is_conversation and not get_current_task_id():
        chat = await work.owner.chat_manager.get_chat(work.envelope.session_id)
        if (
            chat
            and chat.channel == "console"
            and chat.source == "chat"
            and not chat.archived
        ):
            return chat
    raise ValueError(
        "Manage subscriptions from the original Console conversation",
    )
