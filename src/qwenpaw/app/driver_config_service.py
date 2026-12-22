# -*- coding: utf-8 -*-
"""Application service for persisted Driver configuration."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from ..drivers.contracts import DriverCard
from ..drivers.credentials.store import (
    AsyncCredentialStore,
)
from ..drivers.credentials.types import CredentialRecord
from ..drivers.errors import (
    CredentialNotFoundError,
    DriverCardError,
    driver_error_diagnostic,
)
from ..drivers.storage import (
    AsyncDriverCardStore,
    card_path,
)
from .driver_connection import DriverConnection

logger = logging.getLogger(__name__)
_MANAGER_NOT_READY_DETAIL = (
    "Driver manager is not ready yet, please try again later"
)
_CONNECTION_WAIT_SECONDS = 3


class DriverConfigService:
    """Own app-layer DriverCard and credential persistence concerns."""

    def __init__(self, workspace: Any) -> None:
        self._workspace = workspace
        self._reload_tasks: set[asyncio.Task] = set()

    @property
    def cards_dir(self) -> Path:
        return self._workspace.workspace_dir / "drivers"

    @property
    def credential_store(self) -> AsyncCredentialStore:
        manager = getattr(self._workspace, "driver_manager", None)
        if manager is not None and hasattr(manager, "credential_store"):
            return manager.credential_store
        prepared = getattr(self._workspace, "_driver_credential_store", None)
        if prepared is not None:
            return prepared
        return AsyncCredentialStore(
            self._workspace.workspace_dir / "credentials.yaml",
        )

    @property
    def card_store(self) -> AsyncDriverCardStore:
        manager = getattr(self._workspace, "driver_manager", None)
        if manager is not None and hasattr(manager, "card_store"):
            return manager.card_store
        prepared = getattr(self._workspace, "_driver_card_store", None)
        if prepared is not None:
            return prepared
        return AsyncDriverCardStore(self.cards_dir)

    def card_path(self, name: str, *, protocol: str) -> Path:
        try:
            return card_path(self.cards_dir, name, protocol=protocol)
        except DriverCardError as exc:
            raise HTTPException(400, detail=str(exc)) from exc

    async def load_card(self, name: str, *, protocol: str) -> DriverCard:
        path = self.card_path(name, protocol=protocol)
        if not await asyncio.to_thread(path.is_file):
            raise HTTPException(
                404,
                detail=f"{protocol.upper()} client '{name}' not found",
            )
        card = await self.card_store.load_path(path)
        if card.protocol != protocol:
            raise HTTPException(
                404,
                detail=f"{protocol.upper()} client '{name}' not found",
            )
        return card

    async def list_cards(
        self,
        *,
        protocol: str | None = None,
    ) -> list[DriverCard]:
        cards: dict[str, DriverCard] = {}
        for path in await self.card_store.list_paths():
            try:
                card = await self.card_store.load_path(path)
            except Exception as exc:
                logger.warning("Failed to load DriverCard %s: %s", path, exc)
                continue
            if protocol is not None and card.protocol != protocol:
                continue
            cards[card.name] = card
        return sorted(cards.values(), key=lambda item: item.name)

    async def load_optional_credential(
        self,
        ref: str,
    ) -> CredentialRecord | None:
        if not ref:
            return None
        try:
            return await self.credential_store.get(ref)
        except CredentialNotFoundError:
            return None

    async def save_card_if_absent(self, card: DriverCard) -> bool:
        """Persist an imported card without replacing an existing one."""
        saved = await self.card_store.save_if_absent(card)
        if saved:
            await self._request_monitoring(card.protocol)
        return saved

    async def _request_monitoring(self, protocol: str) -> None:
        manager = getattr(self._workspace, "driver_manager", None)
        request = getattr(manager, "request_monitoring", None)
        if request is not None:
            await request(protocol)

    async def reload_driver_best_effort(self, name: str) -> None:
        manager = getattr(self._workspace, "driver_manager", None)
        if manager is None:
            return
        attempt = DriverConnection(self._workspace, name)

        async def reload_if_current():
            # A newer save can win before this background task first runs.
            if self._workspace.driver_connections.get(name) is not attempt:
                return None
            return await manager.reload_driver(name)

        async def reload_background() -> None:
            try:
                result = await attempt.run(reload_if_current())
                logger.info(
                    "Driver %r reload finished (status=%s)",
                    name,
                    result.status if result is not None else "unknown",
                )
            except Exception as exc:
                logger.info(
                    "Driver %r saved but not active yet: %s",
                    name,
                    driver_error_diagnostic(exc),
                )

        task = asyncio.create_task(
            reload_background(),
            name=f"driver-reload:{name}",
        )
        self._reload_tasks.add(task)
        task.add_done_callback(self._reload_tasks.discard)

    async def delete_driver_best_effort(self, name: str) -> None:
        getattr(self._workspace, "driver_connections", {}).pop(name, None)
        manager = getattr(self._workspace, "driver_manager", None)
        if manager is not None:
            try:
                await manager.delete_driver(name)
                return
            except Exception as exc:
                logger.info(
                    "Failed to delete active Driver '%s': %s",
                    name,
                    exc,
                )
        await self.card_store.delete(name)

    def connection_status(self, name: str) -> tuple[str, str | None]:
        attempts = getattr(self._workspace, "driver_connections", {})
        attempt = attempts.get(name)
        if attempt is not None:
            if attempt.error:
                return "failed", attempt.error
            return "connecting", None
        manager = getattr(self._workspace, "driver_manager", None)
        if manager is not None and manager.is_driver_active(name):
            return "active", None
        return "inactive", None

    async def ensure_driver_active(self, name: str, *, protocol: str) -> None:
        # A direct tools request can race the post-save background reload.
        # Timing out this wait must not cancel the shared connection.
        attempt = getattr(self._workspace, "driver_connections", {}).get(name)
        if attempt and not attempt.finished.is_set():
            try:
                await asyncio.wait_for(
                    attempt.finished.wait(),
                    timeout=_CONNECTION_WAIT_SECONDS,
                )
            except TimeoutError:
                pass
        status, error = self.connection_status(name)
        if status != "active":
            reason = (
                f"connection failed ({error})" if error else f"is {status}"
            )
            raise HTTPException(
                503,
                detail=f"{protocol.upper()} client {reason}",
            )

    async def list_driver_capabilities(
        self,
        name: str,
        *,
        protocol: str,
        kind: str,
        request_context: dict[str, str] | None = None,
    ) -> list[Any]:
        manager = getattr(self._workspace, "driver_manager", None)
        if manager is None:
            raise HTTPException(
                503,
                detail=_MANAGER_NOT_READY_DETAIL,
            )
        await self.ensure_driver_active(name, protocol=protocol)
        return await manager.list_driver_capabilities(
            name,
            kind=kind,
            request_context=request_context or {},
        )
