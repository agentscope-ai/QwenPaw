# -*- coding: utf-8 -*-
"""Translate host search calls to the public plugin contract."""

from ....config.context import get_current_session_id
from ....drivers.credentials.store import AsyncCredentialStore
from ....plugins.errors import StaleContextError
from ....plugins.web_search import WebSearchRequest
from ....utils.io_utils import run_sync_io
from .base import SearchProvider
from .credentials import (
    InvalidSettings,
    SettingsConflict,
    plugin_settings,
    search_credential_path,
)


class PluginSearchProvider(SearchProvider):
    def __init__(self, adapter, agent_id, workspace):
        self.adapter = adapter
        self.name = adapter.spec.id
        self.agent_id = agent_id
        self.workspace = workspace

    async def search(self, query: str, max_results: int = 5) -> list[dict]:
        try:
            path = await run_sync_io(search_credential_path, self.workspace)
            settings = await plugin_settings(
                AsyncCredentialStore(path),
                self.adapter,
            )
        except SettingsConflict:
            raise StaleContextError("Search provider unavailable") from None
        except Exception:
            raise InvalidSettings("Cannot load settings") from None
        rows = await self.adapter.search(
            WebSearchRequest(query, max_results),
            settings,
            self.agent_id,
            get_current_session_id() or "",
        )
        return [
            dict(title=row.title, url=row.url, content=row.content)
            for row in rows[:max_results]
        ]
