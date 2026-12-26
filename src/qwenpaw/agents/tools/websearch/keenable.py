# -*- coding: utf-8 -*-
"""Keenable web search with an optional per-agent API key."""

from __future__ import annotations

import httpx

from .base import SearchProvider, _post
from .credentials import read_optional_api_key

_SEARCH_URL = "https://api.keenable.ai/v1/search"


class KeenableProvider(SearchProvider):
    """Use the public endpoint only when the agent has no key."""

    name = "keenable"

    async def search(
        self,
        query: str,
        max_results: int = 5,
    ) -> list[dict]:
        key = (
            await read_optional_api_key("tool/web_search/keenable") or ""
        ).strip()
        headers = {"X-Keenable-Title": "QwenPaw"}
        if key:
            headers["X-API-Key"] = key

        limit = max(1, min(max_results, 50))
        try:
            data = await _post(
                _SEARCH_URL if key else f"{_SEARCH_URL}/public",
                headers=headers,
                payload={"query": query, "max_results": limit},
            )
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            message = f"Keenable search failed (HTTP {status})"
            if status == 429:
                message += ". Rate limit reached. Try again later."
            elif status in (401, 403) and key:
                message += (
                    ". Check the Keenable API key in web_search settings."
                )
            raise ValueError(message) from exc

        if not isinstance(data, dict) or not isinstance(
            data.get("results"),
            list,
        ):
            raise ValueError("Invalid Keenable search response")

        results = []
        for item in data["results"]:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str) or not url.startswith(
                ("https://", "http://"),
            ):
                continue
            snippet = item.get("snippet") or ""
            results.append(
                {
                    "title": item.get("title") or "",
                    "url": url,
                    "snippet": snippet,
                    "content": snippet,
                },
            )
            if len(results) == limit:
                break
        return results
