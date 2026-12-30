# -*- coding: utf-8 -*-
"""You.com search backend (keyless free tier, optional API key)."""

from __future__ import annotations

import logging

import httpx

from .base import SearchProvider, _post
from .credentials import read_optional_api_key

logger = logging.getLogger(__name__)

_CREDENTIAL_REF = "tool/web_search/you"


async def _current_agent_you_key() -> str:
    """Read the optional You.com API key from the current agent's credential store."""
    return (await read_optional_api_key(_CREDENTIAL_REF)) or ""


def _http_error_message(response: httpx.Response, has_key: bool) -> str:
    """Build a readable error message for a failed You.com search request."""
    try:
        body = response.json()
    except ValueError:
        body = None
    detail = ""
    if isinstance(body, dict):
        detail = str(body.get("error") or body.get("errors") or "")
    message = f"You.com search error ({response.status_code})"
    if detail:
        message += f": {detail}"
    if response.status_code == 429:
        if has_key:
            message += ". Rate limit reached; try again in a moment."
        else:
            message += (
                ". The keyless limit may be reached; "
                "add a You.com API key in the web_search tool config."
            )
    elif response.status_code in (401, 403):
        message += (
            ". Check the You.com API key in the web_search tool config."
        )
    return message


class YouProvider(SearchProvider):
    """You.com search backend.

    The API key is optional. Keyless requests go to the free tier with a
    tighter rate limit; when a key is stored, requests carry ``X-API-Key``.
    """

    name = "you"

    # Agent search route; the China-reachable mirror is api.ydc-infra.ai.
    _SEARCH_URL = "https://api.you.com/v1/agents/search"

    async def _request(self, payload: dict, api_key: str) -> dict:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-API-Key"] = api_key
        data = await _post(self._SEARCH_URL, headers=headers, payload=payload)
        if not isinstance(data, dict):
            raise ValueError("You.com search returned a non-object response")
        return data

    async def search(
        self,
        query: str,
        max_results: int = 5,
    ) -> list[dict]:
        payload = {
            "query": query,
            "count": max_results,
        }
        api_key = await _current_agent_you_key()
        try:
            data = await self._request(payload, api_key)
        except httpx.HTTPStatusError as exc:
            raise ValueError(
                _http_error_message(exc.response, bool(api_key)),
            ) from exc
        items = (data.get("results") or {}).get("web") or []
        return [
            {
                "title": item.get("title") or "",
                "url": item.get("url") or "",
                "snippet": item.get("description") or "",
                "content": " ".join(item.get("snippets") or [])
                or item.get("description")
                or "",
            }
            for item in items
        ]


__all__ = ["YouProvider"]
