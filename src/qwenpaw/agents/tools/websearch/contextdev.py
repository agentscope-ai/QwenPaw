# -*- coding: utf-8 -*-
"""Authenticated Context.dev web search for the current agent."""

import asyncio
import ipaddress
import json
import re
from urllib.parse import urlsplit

import httpx

from .base import SearchProvider
from .credentials import read_optional_api_key

_SLOT = "tool/web_search/contextdev"
_URL = "https://api.context.dev/v1/search"
_MAX_BYTES = 2_000_000


class ContextSearchError(ValueError):
    """An error safe to display without suggesting a second provider."""


def _source_url(value: object) -> bool:
    if not isinstance(value, str) or not value.isprintable():
        return False
    if "\\" in value or " " in value or len(value) > 4096:
        return False
    try:
        url = urlsplit(value)
        host = (url.hostname or "").lower().rstrip(".")
        if url.scheme not in ("http", "https") or url.username is not None:
            return False
        if not host or "%" in host or url.port == 0:
            return False
    except ValueError:
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return (
            "." in host
            and not host.endswith((".localhost", ".local", ".internal"))
            and not re.fullmatch(
                r"(?:0x[0-9a-f]+|[0-9]+)",
                host.rsplit(".", 1)[-1],
            )
        )
    return addr.is_global and not addr.is_multicast


async def _search(query: str, limit: int, key: str) -> list:
    headers = {
        "Authorization": f"Bearer {key}",
        "Accept-Encoding": "identity",
    }
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        async with client.stream(
            "POST",
            _URL,
            headers=headers,
            json={"query": query, "limit": limit},
        ) as response:
            if response.status_code != 200:
                raise ContextSearchError(
                    f"Context.dev search returned HTTP {response.status_code}.",
                )
            if (
                response.headers.get("content-encoding", "identity")
                != "identity"
            ):
                raise ContextSearchError("Unexpected Context.dev encoding.")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > _MAX_BYTES:
                    raise ContextSearchError("Context.dev response too large.")
                body.extend(chunk)
    payload = json.loads(body)
    if not isinstance(payload, dict) or not isinstance(
        payload.get("results"),
        list,
    ):
        raise ContextSearchError("Invalid Context.dev search response.")
    return payload["results"][:limit]


class ContextDevProvider(SearchProvider):
    """Send only the query and limit. Never retrieve the source pages."""

    name = "contextdev"

    async def search(self, query: str, max_results: int = 5) -> list[dict]:
        try:
            key = await read_optional_api_key(_SLOT)
            if not key or not re.fullmatch(r"[!-~]+", key):
                raise ContextSearchError(
                    "Set a Context.dev API key in web_search.",
                )
            if max_results <= 0:
                return []
            async with asyncio.timeout(30):
                rows = await _search(query, min(max_results, 100), key)
            if await read_optional_api_key(_SLOT) != key:
                raise ContextSearchError("Context.dev credentials changed.")
        except ContextSearchError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise ContextSearchError("Context.dev search timed out.") from None
        except Exception:
            # Transport and credential exceptions can contain sensitive data.
            raise ContextSearchError("Context.dev search failed.") from None

        results = []
        for row in rows:
            if not isinstance(row, dict) or not _source_url(row.get("url")):
                continue
            title = row.get("title")
            snippet = row.get("description") or row.get("snippet") or ""
            if not isinstance(title, str) or not isinstance(snippet, str):
                continue
            if any(key in field for field in (title, snippet, row["url"])):
                continue
            text = " ".join(snippet.split())[:4000]
            results.append(
                {
                    "title": " ".join(title.split())[:500],
                    "url": row["url"],
                    "snippet": text,
                    "content": text,
                },
            )
        return results
