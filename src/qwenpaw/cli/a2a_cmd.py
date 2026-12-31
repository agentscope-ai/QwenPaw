# -*- coding: utf-8 -*-
"""Operate an A2A 1.0 HTTP+JSON endpoint without running an agent locally."""

from __future__ import annotations

import json
import os
from urllib.parse import quote
from uuid import uuid4

import click
import httpx

from ..constant import DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
from ..utils.http import is_loopback_url
from ..utils.runtime_api import api_client
from .http import print_json, resolve_base_url


@click.group("a2a")
@click.option("--url", help="HTTP+JSON interface URL from the agent card.")
@click.option("--agent-id", help="Select a QwenPaw workspace.")
@click.pass_context
def a2a_group(ctx, url, agent_id):
    """Use A2A 1.0. Set QWENPAW_A2A_TOKEN for Bearer authentication."""
    root = resolve_base_url(ctx, None)
    endpoint = url or f"{root}/api/a2a"
    if not endpoint.startswith("https://") and not is_loopback_url(endpoint):
        raise click.ClickException("Remote A2A endpoints require HTTPS")
    client = ctx.with_resource(api_client(endpoint))
    client.headers.update(
        {"A2A-Version": "1.0", "Content-Type": "application/a2a+json"},
    )
    if token := os.getenv("QWENPAW_A2A_TOKEN"):
        client.headers["Authorization"] = f"Bearer {token}"
    if agent_id:
        client.headers["X-Agent-Id"] = agent_id
    ctx.obj = client


def _request(client, method, path, stream=False, **kwargs):
    try:
        with client.stream(method, path, **kwargs) as response:
            if not response.is_success:
                response.read()
                try:
                    reason = response.json()["error"]["message"]
                except (ValueError, KeyError, TypeError):
                    reason = response.reason_phrase
                raise click.ClickException(
                    f"HTTP {response.status_code} {reason}",
                )
            if stream:
                if "text/event-stream" not in response.headers.get(
                    "content-type",
                    "",
                ):
                    raise click.ClickException("Expected an A2A event stream")
                for line in response.iter_lines():
                    if line.startswith("data:"):
                        event = json.loads(line[5:])
                        if "error" in event:
                            raise click.ClickException(
                                event["error"].get("message", "Stream failed"),
                            )
                        print_json(event)
            else:
                response.read()
                print_json(response.json())
    except (httpx.HTTPError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@a2a_group.command()
@click.pass_obj
def card(client):
    """Read the well-known agent card from this deployment."""
    path = client.base_url.path.removesuffix("/api/a2a/")
    if path == client.base_url.path:
        path = ""
    url = client.base_url.copy_with(path=f"{path}/.well-known/agent-card.json")
    _request(client, "GET", url)


@a2a_group.command()
@click.argument("text")
@click.option("--context-id", help="Continue an existing context.")
@click.option("--message-id", help="Reuse this ID for an identical retry.")
@click.option("--wait", is_flag=True, help="Wait for the result.")
@click.option("--stream", is_flag=True, help="Follow task updates via SSE.")
@click.pass_obj
def send(client, text, context_id, message_id, wait, stream):
    """Send text and return the task handle."""
    message = {
        "role": "ROLE_USER",
        "messageId": message_id or uuid4().hex,
        "parts": [{"text": text}],
    }
    if context_id:
        message["contextId"] = context_id
    # Keep connect, write and pool bounds short during a long read.
    timeout = (30, DEFAULT_STREAM_TASK_TIMEOUT_SECONDS, 30, 30)
    _request(
        client,
        "POST",
        "/message:stream" if stream else "/message:send",
        stream=stream,
        timeout=timeout if wait else client.timeout,
        json={
            "message": message,
            "configuration": {"returnImmediately": not (stream or wait)},
        },
    )


@a2a_group.command("list")
@click.option("--context-id")
@click.option("--page-token")
@click.pass_obj
def list_tasks(client, context_id, page_token):
    """List tasks accessible to this credential."""
    params = {}
    if context_id:
        params["contextId"] = context_id
    if page_token:
        params["pageToken"] = page_token
    _request(client, "GET", "tasks", params=params)


@a2a_group.command()
@click.argument("task_id")
@click.option("--follow", is_flag=True, help="Subscribe to an active task.")
@click.pass_obj
def get(client, task_id, follow):
    """Read task state and artifacts."""
    path = f"tasks/{quote(task_id, safe='')}"
    if follow:
        _request(client, "POST", path + ":subscribe", stream=True, json={})
    else:
        _request(client, "GET", path)


@a2a_group.command()
@click.argument("task_id")
@click.pass_obj
def cancel(client, task_id):
    """Request cancellation of an active task."""
    path = f"tasks/{quote(task_id, safe='')}:cancel"
    _request(client, "POST", path, json={})
