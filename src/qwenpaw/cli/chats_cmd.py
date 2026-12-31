# -*- coding: utf-8 -*-
"""CLI commands for managing chats via HTTP API (/chats)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional
from uuid import uuid4

import click
import httpx

from .http import print_json, resolve_api_endpoint
from ..app.channels.schema import DEFAULT_CHANNEL
from ..utils.runtime_api import api_client as client


@click.group("chats")
def chats_group() -> None:
    """Manage chat sessions via the HTTP API (/chats).

    \b
    Common examples:
      qwenpaw chats list                    # List all chats
      qwenpaw chats list --user-id alice    # Filter by user
      qwenpaw chats get <chat_id>           # View details
      qwenpaw chats status <chat_id>        # Read the active run ID
      qwenpaw chats send <chat_id> "CI passed" --intent inject
      qwenpaw chats subscriptions <chat_id>   # Discover sources and active rules
      qwenpaw chats stop <chat_id> --run-id <run_id>
      qwenpaw chats create --session-id s1 --user-id u1
      qwenpaw chats delete <chat_id>        # Delete a chat
    """


@chats_group.command("list")
@click.option(
    "--user-id",
    default=None,
    help="Filter by user ID, e.g. alice",
)
@click.option(
    "--channel",
    default=None,
    help="Filter by channel: console/imessage/dingtalk/discord/qq",
)
@click.option(
    "--base-url",
    default=None,
    help="Override API base URL, e.g. http://127.0.0.1:8088",
)
@click.option(
    "--agent-id",
    default="default",
    help="Agent ID (defaults to 'default')",
)
@click.pass_context
def list_chats(
    ctx: click.Context,
    user_id: Optional[str],
    channel: Optional[str],
    base_url: Optional[str],
    agent_id: str,
) -> None:
    """List all chats, optionally filtered by user_id or channel.

    \b
    Examples:
      qwenpaw chats list
      qwenpaw chats list --user-id alice
      qwenpaw chats list --channel discord
      qwenpaw chats list --user-id alice --channel discord
    """
    base_url = resolve_api_endpoint(ctx, base_url)
    params: dict[str, str] = {}
    if user_id:
        params["user_id"] = user_id
    if channel:
        params["channel"] = channel
    with client(base_url) as c:
        headers = {"X-Agent-Id": agent_id}
        r = c.get("/chats", params=params, headers=headers)
        r.raise_for_status()
        print_json(r.json())


@chats_group.command("get")
@click.argument("chat_id")
@click.option("--base-url", default=None, help="Override API base URL")
@click.option(
    "--agent-id",
    default="default",
    help="Agent ID (defaults to 'default')",
)
@click.pass_context
def get_chat(
    ctx: click.Context,
    chat_id: str,
    base_url: Optional[str],
    agent_id: str,
) -> None:
    """View details of a specific chat (including message history).

    \b
    CHAT_ID  Chat UUID, obtainable via `qwenpaw chats list`.

    \b
    Examples:
      qwenpaw chats get 823845fe-dd13-43c2-ab8b-d05870602fd8
    """
    base_url = resolve_api_endpoint(ctx, base_url)
    with client(base_url) as c:
        headers = {"X-Agent-Id": agent_id}
        r = c.get(
            f"/chats/{chat_id}",
            headers=headers,
            params={"full_history": "true"},
        )
        if r.status_code == 404:
            raise click.ClickException(f"chat not found: {chat_id}")
        r.raise_for_status()
        print_json(r.json())


def _chat_request(ctx, base_url, agent_id, method, path, **kwargs):
    """Print the host's receipt, including a refusal, for shell callers."""
    try:
        with client(resolve_api_endpoint(ctx, base_url)) as api:
            response = api.request(
                method,
                path,
                headers={"X-Agent-Id": agent_id},
                **kwargs,
            )
            response.raise_for_status()
            result = response.json()
    except httpx.HTTPStatusError as exc:
        raise click.ClickException(exc.response.text) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    print_json(result)
    if (
        result.get("disposition") == "rejected"
        or result.get("stopped") is False
    ):
        ctx.exit(1)


@chats_group.command("status")
@click.argument("chat_id")
@click.option("--base-url", help="Override API base URL")
@click.option("--agent-id", default="default", show_default=True)
@click.pass_context
def chat_status(ctx, chat_id, base_url, agent_id):
    """Read the current run ID without starting work."""
    _chat_request(ctx, base_url, agent_id, "GET", f"/chats/{chat_id}/status")


@chats_group.command("send")
@click.argument("chat_id")
@click.argument("text")
@click.option(
    "--intent",
    type=click.Choice(["auto", "inject", "steer", "follow_up", "interrupt"]),
    default="auto",
    show_default=True,
)
@click.option("--run-id", help="Required for steer and interrupt.")
@click.option("--event-id", help="Reuse for identical retries.")
@click.option("--base-url", help="Override API base URL")
@click.option("--agent-id", default="default", show_default=True)
@click.pass_context
def send_chat(
    ctx,
    chat_id,
    text,
    intent,
    run_id,
    event_id,
    base_url,
    agent_id,
):
    """Submit text to an existing Console chat. Inject adds passive context."""
    if intent in ("steer", "interrupt"):
        if not run_id or not run_id.strip():
            raise click.UsageError(f"--run-id is required for {intent}")
    elif run_id is not None:
        raise click.UsageError("--run-id requires steer or interrupt")
    if not text.strip() or (event_id is not None and not event_id.strip()):
        raise click.UsageError("Text and event ID must not be blank")
    _chat_request(
        ctx,
        base_url,
        agent_id,
        "POST",
        "/console/chat/input",
        json={
            "chat_id": chat_id,
            "input_id": event_id or uuid4().hex,
            "intent": intent,
            "expected_run_id": run_id,
            "input": [
                {"role": "user", "content": [{"type": "text", "text": text}]},
            ],
        },
    )


@chats_group.command("subscriptions")
@click.argument("chat_id")
@click.option(
    "--add",
    help="JSON subscription with source, topic, match and effects.",
)
@click.option("--remove", help="Subscription ID to revoke.")
@click.option("--base-url", help="Override API base URL")
@click.option("--agent-id", default="default", show_default=True)
@click.pass_context
def subscriptions(ctx, chat_id, add, remove, base_url, agent_id):
    """List sources and rules, add a rule or revoke it in this conversation.

    \b
    qwenpaw chats subscriptions CHAT --add '{"source":"plugin:quotes","topic":"market.price","match":{"symbol":"BABA"}}'
    """
    path = f"/console/chat/{chat_id}/subscriptions"
    if add is not None:
        if remove is not None:
            raise click.UsageError("Use --add or --remove separately")
        try:
            rule = json.loads(add)
        except ValueError as exc:
            raise click.BadParameter(str(exc), param_hint="--add") from exc
        _chat_request(ctx, base_url, agent_id, "POST", path, json=rule)
    elif remove:
        _chat_request(ctx, base_url, agent_id, "DELETE", f"{path}/{remove}")
    else:
        _chat_request(ctx, base_url, agent_id, "GET", path)


@chats_group.command("follow-up")
@click.argument("chat_id")
@click.argument("task_id")
@click.option("--disable", is_flag=True, help="Restore passive delivery.")
@click.option("--base-url", help="Override API base URL")
@click.option("--agent-id", default="default", show_default=True)
@click.pass_context
def task_follow_up(ctx, chat_id, task_id, disable, base_url, agent_id):
    """Continue analysis here when a delegated background task finishes."""
    _chat_request(
        ctx,
        base_url,
        agent_id,
        "POST",
        f"/console/chat/task/{task_id}/follow-up",
        params={"chat_id": chat_id, "enabled": not disable},
    )


@chats_group.command("stop")
@click.argument("chat_id")
@click.option("--run-id", required=True, help="The exact run to stop.")
@click.option("--base-url", help="Override API base URL")
@click.option("--agent-id", default="default", show_default=True)
@click.pass_context
def stop_chat(ctx, chat_id, run_id, base_url, agent_id):
    """Stop only the specified run. The host rejects a stale target."""
    if not run_id.strip():
        raise click.UsageError("--run-id must not be blank")
    _chat_request(
        ctx,
        base_url,
        agent_id,
        "POST",
        "/console/chat/stop",
        params={"chat_id": chat_id, "expected_run_id": run_id},
    )


@chats_group.command("create")
@click.option(
    "-f",
    "--file",
    "file_",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Create from JSON file (mutually exclusive with inline args)",
)
@click.option(
    "--name",
    default="New Chat",
    help="Chat name (default 'New Chat')",
)
@click.option(
    "--session-id",
    default=None,
    help="Session identifier, format: channel:user_id (required inline)",
)
@click.option(
    "--user-id",
    default=None,
    help="User ID (required for inline creation)",
)
@click.option(
    "--channel",
    default=DEFAULT_CHANNEL,
    help=(
        f"Channel name: console/imessage/dingtalk/discord/qq "
        f"(default {DEFAULT_CHANNEL})"
    ),
)
@click.option("--base-url", default=None, help="Override API base URL")
@click.option(
    "--agent-id",
    default="default",
    help="Agent ID (defaults to 'default')",
)
@click.pass_context
def create_chat(
    ctx: click.Context,
    file_: Optional[Path],
    name: str,
    session_id: Optional[str],
    user_id: Optional[str],
    channel: str,
    base_url: Optional[str],
    agent_id: str,
) -> None:
    """Create a new chat.

    Use -f to specify a JSON file, or use inline parameters.

    \b
    Inline creation examples:
      qwenpaw chats create --session-id "discord:alice" \\
        --user-id alice --name "My Chat"
      qwenpaw chats create --session-id s1 --user-id u1 \\
        --channel imessage

    \b
    JSON file creation example:
      qwenpaw chats create -f chat.json
    """
    base_url = resolve_api_endpoint(ctx, base_url)
    if file_ is not None:
        payload = json.loads(file_.read_text(encoding="utf-8"))
    else:
        if not session_id:
            raise click.UsageError(
                "--session-id is required for inline creation",
            )
        if not user_id:
            raise click.UsageError(
                "--user-id is required for inline creation",
            )
        # Leave "id" out: the server assigns one, and ChatSpec rejects ""
        # because storage_id is derived from it.
        payload = {
            "name": name,
            "session_id": session_id,
            "user_id": user_id,
            "channel": channel,
            "meta": {},
        }
    with client(base_url) as c:
        headers = {"X-Agent-Id": agent_id}
        r = c.post("/chats", json=payload, headers=headers)
        r.raise_for_status()
        print_json(r.json())


@chats_group.command("update")
@click.argument("chat_id")
@click.option("--name", required=True, help="New chat name")
@click.option("--base-url", default=None, help="Override API base URL")
@click.option(
    "--agent-id",
    default="default",
    help="Agent ID (defaults to 'default')",
)
@click.pass_context
def update_chat(
    ctx: click.Context,
    chat_id: str,
    name: str,
    base_url: Optional[str],
    agent_id: str,
) -> None:
    """Update chat name.

    \b
    CHAT_ID  Chat UUID, obtainable via `qwenpaw chats list`.

    \b
    Examples:
      qwenpaw chats update <chat_id> --name "Renamed Chat"
    """
    base_url = resolve_api_endpoint(ctx, base_url)
    headers = {"X-Agent-Id": agent_id}
    payload = {"name": name}
    with client(base_url) as c:
        r = c.put(f"/chats/{chat_id}", json=payload, headers=headers)
        if r.status_code == 404:
            raise click.ClickException(f"chat not found: {chat_id}")
        r.raise_for_status()
        print_json(r.json())


@chats_group.command("delete")
@click.argument("chat_id")
@click.option("--base-url", default=None, help="Override API base URL")
@click.option(
    "--agent-id",
    default="default",
    help="Agent ID (defaults to 'default')",
)
@click.pass_context
def delete_chat(
    ctx: click.Context,
    chat_id: str,
    base_url: Optional[str],
    agent_id: str,
) -> None:
    """Delete a specific chat.

    Only deletes Chat metadata; does not clear Redis session state.

    \b
    CHAT_ID  Chat UUID, obtainable via `qwenpaw chats list`.

    \b
    Examples:
      qwenpaw chats delete 823845fe-dd13-43c2-ab8b-d05870602fd8
    """
    base_url = resolve_api_endpoint(ctx, base_url)
    with client(base_url) as c:
        headers = {"X-Agent-Id": agent_id}
        r = c.delete(f"/chats/{chat_id}", headers=headers)
        if r.status_code == 404:
            raise click.ClickException(f"chat not found: {chat_id}")
        r.raise_for_status()
        print_json(r.json())
