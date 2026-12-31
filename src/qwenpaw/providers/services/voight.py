# -*- coding: utf-8 -*-
"""Voight service capabilities and request policy."""

import httpx

from ..openai_provider import OpenAIProvider


class VoightProvider(OpenAIProvider):
    """Check the key itself, because the Voight model list is public."""

    async def check_connection(self, timeout: float = 5) -> tuple[bool, str]:
        """Ask the key endpoint, which refuses a key that is not valid."""
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.get(
                    f"{self.base_url.rstrip('/')}/key",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                response.raise_for_status()
            return True, ""
        except httpx.HTTPError as exc:
            return False, self.connection_error_message(exc)
