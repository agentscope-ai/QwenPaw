# -*- coding: utf-8 -*-
"""Desearch web search backend."""

from __future__ import annotations

import httpx

from .base import SearchProvider, _TIMEOUT
from .credentials import read_optional_api_key

_CREDENTIAL_REF = "tool/web_search/desearch"
_SEARCH_URL = "https://api.desearch.ai/web"


class DesearchProvider(SearchProvider):
    """Search one page of Desearch results using the current agent's key."""

    name = "desearch"

    async def search(self, query: str, max_results: int = 5) -> list[dict]:
        if max_results <= 0:
            return []

        api_key = (await read_optional_api_key(_CREDENTIAL_REF) or "").strip()
        if not api_key:
            raise ValueError(
                "Set a Desearch API key in the web_search tool configuration.",
            )

        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                response = await client.get(
                    _SEARCH_URL,
                    params={"query": query},
                    headers={"Authorization": api_key},
                )
                response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            # The response body may contain credential details.
            raise ValueError(
                f"Desearch search failed (HTTP {exc.response.status_code}).",
            ) from None
        except (httpx.RequestError, ValueError):
            raise ValueError("Desearch search request failed.") from None

        try:
            items = response.json()["data"]
            if not isinstance(items, list):
                raise TypeError
            return [
                {
                    "title": item["title"],
                    "url": item["link"],
                    "snippet": item["snippet"],
                    "content": item["snippet"],
                }
                for item in items[:max_results]
            ]
        except (ValueError, TypeError, KeyError):
            raise ValueError(
                "Desearch returned an invalid search response.",
            ) from None


__all__ = ["DesearchProvider"]
