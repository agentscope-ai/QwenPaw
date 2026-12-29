# -*- coding: utf-8 -*-
# Provider companion modules share ownership of runtime-only state.
# pylint: disable=protected-access
"""Persistence and migration operations for ProviderManager."""

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterator, Literal
from urllib.parse import urlsplit

from ..config.config import ModelSlotConfig, ModelType
from ..exceptions import ProviderError
from ..security.secret_store import (
    PROVIDER_SECRET_FIELDS,
    decrypt_dict_fields,
    encrypt_dict_fields,
    is_encrypted,
)
from ..utils.io_utils import (
    get_sync_path_lock,
    run_async_to_completion,
    run_sync_io,
)
from .anthropic_provider import AnthropicProvider
from .dashscope_provider import DashScopeProvider
from .gemini_provider import GeminiProvider
from .ollama_provider import OllamaProvider
from .openai_provider import OpenAIProvider
from .openai_response_provider import OpenAIResponseProvider
from .openrouter_provider import OpenRouterProvider
from .typesafe_provider import TypeSafeProvider
from .model_sync import invalidate_api_metadata
from .provider import ModelInfo, Provider, ProviderInfo
from .provider_manager_host import ProviderManagerHost
from .provider_discovery import (
    DISCOVERY_MODEL_FIELDS as _DISCOVERY_MODEL_FIELDS,
)
from .provider_model_state import (
    migrate_provider_snapshot,
    restore_model_state,
    serialize_model_state,
)
from .provider_discovery_policy import apply_custom_discovery_policy
from . import provider_persistence
from .provider_update_fields import (
    AVAILABILITY_MODEL_FIELDS as _AVAILABILITY_MODEL_FIELDS,
    CAPABILITY_MODEL_FIELDS as _CAPABILITY_MODEL_FIELDS,
    CONNECTION_CONFIG_FIELDS as _CONNECTION_CONFIG_FIELDS,
    PluginUpdateKind,
)

logger = logging.getLogger(__name__)


class InvalidSystemOneURL(ValueError):
    """The custom SystemOne endpoint is not an HTTP(S) URL."""

    def __init__(self) -> None:
        super().__init__("SystemOne requires a base URL")


_LEGACY_LOCAL_PROVIDER_NAME = "QwenPaw Local"

ProviderStorageKind = Literal["builtin", "custom", "plugin"]


# The host's stubs are implemented by ProviderManager / the sibling
# mixin once the class is assembled; this mixin never instantiates
# standalone, so the inherited "abstract" members are intentional.
class ProviderManagerPersistenceMixin(
    ProviderManagerHost,
):  # pylint: disable=abstract-method
    """Provide provider snapshot persistence and migration operations."""

    def saved_plugin_provider_infos(self) -> dict[str, ProviderInfo]:
        """Read unavailable plugin providers without loading their code."""
        result = {}
        for path in self.plugin_path.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                info = ProviderInfo.model_validate(
                    decrypt_dict_fields(data, PROVIDER_SECRET_FIELDS),
                )
                key = self._normalize_provider_id(info.id)
                if (
                    key not in self.plugin_providers
                    and self._remember_provider_path(
                        "plugin",
                        key,
                        path,
                    )
                ):
                    result[key] = info
            except (OSError, ValueError, TypeError) as exc:
                logger.warning(
                    "Cannot read plugin provider snapshot %s: %s",
                    path,
                    exc,
                )
        return result

    async def update_saved_plugin_provider_async(
        self,
        provider_id: str,
        values: dict,
    ) -> ProviderInfo | None:
        """Serialize a retained configuration edit with plugin registration."""
        provider_key = self._normalize_provider_id(provider_id)
        lock = self._provider_save_locks.setdefault(
            provider_key,
            asyncio.Lock(),
        )
        async with lock:
            return await run_sync_io(
                self.update_saved_plugin_provider,
                provider_key,
                values,
            )

    def update_saved_plugin_provider(
        self,
        provider_id: str,
        values: dict,
    ) -> ProviderInfo | None:
        """Merge edits into an unregistered plugin's existing snapshot."""
        provider_key = self._normalize_provider_id(provider_id)
        if provider_key in self.plugin_providers:
            return None
        path = self._provider_path_for_kind("plugin", provider_key)
        with get_sync_path_lock(path):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None
            current = decrypt_dict_fields(raw, PROVIDER_SECRET_FIELDS)
            updates = {
                key: value
                for key, value in values.items()
                if value is not None
            }
            before = ProviderInfo.model_validate(current)
            if self._normalize_provider_id(before.id) != provider_key:
                return None
            candidate = ProviderInfo.model_validate({**current, **updates})
            changed = {
                key
                for key in _CONNECTION_CONFIG_FIELDS.intersection(updates)
                if getattr(before, key, None) != getattr(candidate, key, None)
            }
            if changed:
                self._reset_model_availability(candidate)
                invalidate_api_metadata(candidate)
                candidate.models_syncing = False
                for key in ("models", "extra_models"):
                    updates[key] = [
                        {**original, **model.model_dump(mode="json")}
                        for original, model in zip(
                            current.get(key, ()),
                            getattr(candidate, key),
                        )
                    ]
                for key in (
                    "discovered_models",
                    "models_last_synced_at",
                    "models_last_sync_error",
                    "models_syncing",
                ):
                    updates[key] = getattr(candidate, key)
            secured = encrypt_dict_fields(updates, PROVIDER_SECRET_FIELDS)
            provider_persistence.write_snapshot_payload(
                {**raw, **secured},
                path,
            )
        return candidate

    def _is_ephemeral_provider(
        self,
        provider_id: str,
        provider: Provider | None = None,
    ) -> bool:
        """Return whether a provider must never be written to disk."""
        normalized = self._normalize_provider_id(provider_id)
        ephemeral_ids = getattr(self, f"_ephemeral_provider_ids", set())
        return normalized in ephemeral_ids or bool(
            getattr(provider, f"ephemeral", False),
        )

    async def _mutate_provider_async(
        self,
        provider_id: str,
        operation: Callable[[Provider], Awaitable[Any]],
    ) -> Any:
        """Persist a provider mutation before committing live state."""
        provider_id = self._normalize_provider_id(provider_id)
        lock = self._provider_save_locks.setdefault(
            provider_id,
            asyncio.Lock(),
        )
        async with lock:
            revision = self._provider_revision(provider_id)
            provider = await run_sync_io(self.get_provider, provider_id)
            if provider is None:
                return None
            candidate = provider.configuration_snapshot()
            result = await operation(candidate)
            snapshot = candidate.configuration_snapshot()
            is_ephemeral = self._is_ephemeral_provider(
                provider_id,
                provider,
            ) or self._is_ephemeral_provider(provider_id, snapshot)
            if is_ephemeral:
                snapshot.ephemeral = True

                async def commit_ephemeral() -> None:
                    installed = await self._commit_ephemeral_provider_snapshot(
                        provider_id,
                        snapshot,
                        expected_revision=revision,
                    )
                    if installed:
                        self._bump_provider_revision(provider_id)

                await run_async_to_completion(commit_ephemeral())
                return result

            provider_path = await self._provider_config_path_async(provider_id)

            async def persist_and_commit() -> None:
                await run_sync_io(
                    self._save_provider_snapshot_locked,
                    provider_id,
                    snapshot,
                    provider_path,
                )
                await self._commit_provider_snapshot(provider_id, snapshot)
                self._bump_provider_revision(provider_id)

            await run_async_to_completion(persist_and_commit())
            return result

    def _save_provider(
        self,
        provider: Provider,
        is_builtin: bool = False,
        skip_if_exists: bool = False,
    ):
        """Save a provider configuration to disk.

        Sensitive fields (``api_key``) are encrypted before writing.
        """
        if self._is_ephemeral_provider(provider.id, provider):
            return
        storage_kind: ProviderStorageKind = (
            "builtin" if is_builtin else "custom"
        )
        provider_path = self._provider_path_for_kind(
            storage_kind,
            provider.id,
        )
        with get_sync_path_lock(provider_path):
            if skip_if_exists and provider_path.exists():
                return
            self._save_provider_snapshot(
                provider.id,
                provider,
                provider_path=provider_path,
            )

    @staticmethod
    def _copy_model_fields(
        target: Provider,
        source: Provider,
        model_id: str,
        fields: tuple[str, ...] | set[str],
    ) -> None:
        """Copy operation-owned fields for one model between snapshots."""
        for target_collection, source_collection in zip(
            (
                target.models,
                target.extra_models,
                target.discovered_models,
            ),
            (
                source.models,
                source.extra_models,
                source.discovered_models,
            ),
        ):
            target_model = next(
                (model for model in target_collection if model.id == model_id),
                None,
            )
            source_model = next(
                (model for model in source_collection if model.id == model_id),
                None,
            )
            if target_model is None or source_model is None:
                continue
            for field in fields:
                if field in source_model.__class__.model_fields:
                    setattr(target_model, field, getattr(source_model, field))

    def _merge_plugin_snapshot(
        self,
        provider_id: str,
        result: Provider,
        update_kind: PluginUpdateKind,
        *,
        model_id: str | None,
        fields: set[str] | None,
    ) -> Provider:
        """Merge an operation result into the latest plugin snapshot."""
        plugin = self.plugin_providers[provider_id]
        latest = plugin["class"](**plugin["info"].model_dump())
        if update_kind == "replace":
            return result.configuration_snapshot()
        if update_kind == "config":
            for field in fields or set():
                if field in latest.__class__.model_fields:
                    setattr(latest, field, getattr(result, field))
            if _CONNECTION_CONFIG_FIELDS.intersection(fields or set()):
                self._reset_model_availability(latest)
                invalidate_api_metadata(latest)
            return latest
        if update_kind == "discovery":
            latest.discovered_models = [
                model.model_copy(deep=True)
                for model in result.discovered_models
            ]
            latest.models_last_synced_at = result.models_last_synced_at
            latest.models_last_sync_error = result.models_last_sync_error
            latest.models_syncing = result.models_syncing
            for model in result.all_models():
                self._copy_model_fields(
                    latest,
                    result,
                    model.id,
                    _DISCOVERY_MODEL_FIELDS,
                )
            return latest
        return self._merge_plugin_model_update(
            latest,
            result,
            update_kind=update_kind,
            model_id=model_id,
            fields=fields,
        )

    def _merge_plugin_model_update(
        self,
        latest: Provider,
        result: Provider,
        *,
        update_kind: PluginUpdateKind,
        model_id: str | None,
        fields: set[str] | None,
    ) -> Provider:
        """Merge a model-scoped operation into a plugin snapshot."""
        if model_id is None:
            raise ValueError(f"{update_kind} requires a model ID")
        if update_kind == "availability":
            if (
                latest.get_model_info(model_id) is None
                and latest.get_discovered_model_info(model_id) is None
            ):
                card = result.get_discovered_model_info(model_id)
                if card is not None:
                    latest.discovered_models.append(card.model_copy(deep=True))
            self._copy_model_fields(
                latest,
                result,
                model_id,
                _AVAILABILITY_MODEL_FIELDS,
            )
        elif update_kind == "configured_add":
            latest.removed_model_ids = [
                item for item in latest.removed_model_ids if item != model_id
            ]
            added = next(
                (
                    model
                    for model in result.extra_models
                    if model.id == model_id
                ),
                None,
            )
            if added is not None:
                latest.extra_models = [
                    model
                    for model in latest.extra_models
                    if model.id != model_id
                ]
                latest.extra_models.append(added.model_copy(deep=True))
        elif update_kind == "configured_delete":
            removed_ids = set(latest.removed_model_ids)
            removed_ids.add(model_id)
            latest.removed_model_ids = sorted(removed_ids)
            latest.extra_models = [
                model for model in latest.extra_models if model.id != model_id
            ]
            latest.discovered_models = [
                model
                for model in latest.discovered_models
                if model.id != model_id
            ]
        elif update_kind == "configured_update":
            model_fields = set(fields or set())
            model_fields.add("config_overrides")
            if "max_input_length" in model_fields:
                model_fields.add("max_input_length_configured")
            self._copy_model_fields(
                latest,
                result,
                model_id,
                model_fields,
            )
        elif update_kind == "capability":
            self._copy_model_fields(
                latest,
                result,
                model_id,
                _CAPABILITY_MODEL_FIELDS,
            )
        return latest

    async def save_provider_config_async(
        self,
        provider_id: str,
        provider: Provider | None = None,
        *,
        update_kind: PluginUpdateKind = "replace",
        model_id: str | None = None,
        fields: set[str] | None = None,
    ) -> None:
        """Persist provider state without blocking the event loop."""
        provider_id = self._normalize_provider_id(provider_id)
        if provider is None:
            provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            return
        lock = self._provider_save_locks.setdefault(
            provider_id,
            asyncio.Lock(),
        )
        async with lock:
            await run_async_to_completion(
                self._save_provider_config_locked(
                    provider_id,
                    provider,
                    update_kind=update_kind,
                    model_id=model_id,
                    fields=fields,
                ),
            )

    async def _save_provider_config_locked(
        self,
        provider_id: str,
        provider: Provider,
        *,
        update_kind: PluginUpdateKind,
        model_id: str | None,
        fields: set[str] | None,
    ) -> None:
        """Save a provider while its per-provider lock is held."""
        is_ephemeral = self._is_ephemeral_provider(provider_id, provider)
        if provider_id in self.plugin_providers:
            snapshot = self._merge_plugin_snapshot(
                provider_id,
                provider,
                update_kind,
                model_id=model_id,
                fields=fields,
            )
        else:
            snapshot = self._merge_provider_snapshot(
                provider_id,
                provider,
                update_kind,
                model_id=model_id,
                fields=fields,
            )
        if is_ephemeral or self._is_ephemeral_provider(provider_id, snapshot):
            snapshot.ephemeral = True
            await self._commit_ephemeral_provider_snapshot(
                provider_id,
                snapshot,
            )
            return
        provider_path = await self._provider_config_path_async(provider_id)
        await run_sync_io(
            self._save_provider_snapshot_locked,
            provider_id,
            snapshot,
            provider_path,
        )
        await self._commit_provider_snapshot(provider_id, snapshot)

    def _swap_ephemeral_provider_snapshot(
        self,
        provider_id: str,
        rebuilt: Provider,
    ) -> tuple[Provider | None, bool]:
        """Atomically verify session ownership and swap on the event loop."""
        ephemeral_ids = getattr(self, f"_ephemeral_provider_ids", set())
        if provider_id not in ephemeral_ids:
            return None, False
        current = self.custom_providers.get(provider_id)
        if current is None:
            return None, False
        if getattr(current, f"_request_session", None) != getattr(
            rebuilt,
            f"_request_session",
            None,
        ):
            return None, False
        # pylint: disable=protected-access
        rebuilt._billing_blocks = current._billing_blocks
        rebuilt._billing_blocks.clear()
        rebuilt._billing_blocks.update(
            model.id
            for model in {
                item.id: item
                for item in rebuilt.discovered_models + rebuilt.all_models()
            }.values()
            if model.requires_paid_confirmation
        )
        rebuilt.ephemeral = True
        self.custom_providers[provider_id] = rebuilt
        # The saved default belongs to the model overridden by ACP.
        for model_type in self._invalid_default_types(provider_id, rebuilt):
            self.default_models[model_type] = None
        return current, True

    async def _commit_ephemeral_provider_snapshot(
        self,
        provider_id: str,
        snapshot: Provider,
        *,
        expected_revision: int | None = None,
    ) -> bool:
        """Rebuild off-loop, then verify session and swap on the event loop."""
        if expected_revision is None:
            expected_revision = self._provider_revision(provider_id)
        rebuilt = await run_sync_io(snapshot.configuration_snapshot)
        # A synchronous update can replace the provider in the same session.
        if self._provider_revision(provider_id) != expected_revision:
            return False
        current, installed = self._swap_ephemeral_provider_snapshot(
            provider_id,
            rebuilt,
        )
        if not installed:
            return False
        if current is not None:
            try:
                await current.close()
            except Exception:
                logger.warning(f"Could not close retired provider resources")
        return True

    async def _commit_provider_snapshot(
        self,
        provider_id: str,
        snapshot: Provider,
    ) -> None:
        """Replace runtime instances only after configuration is saved."""
        current = await run_sync_io(
            self._install_provider_snapshot,
            provider_id,
            snapshot,
        )
        await self.clear_invalid_default_models(provider_id, snapshot)
        if current is not None:
            try:
                await current.close()
            except Exception:
                logger.warning(f"Could not close retired provider resources")

    def _install_provider_snapshot(
        self,
        provider_id: str,
        snapshot: Provider,
    ) -> Provider | None:
        """Install a rebuilt instance and retain the shared billing guard."""
        if provider_id in self.plugin_providers:
            registration = self.plugin_providers[provider_id]
            registration["info"] = snapshot.configuration_snapshot()
            return None
        current = self.get_provider(provider_id)
        rebuilt = snapshot.configuration_snapshot()
        registry = (
            self.builtin_providers
            if provider_id in self.builtin_providers
            else self.custom_providers
        )
        if current is not None:
            rebuilt._billing_blocks = current._billing_blocks
        rebuilt._billing_blocks.clear()
        rebuilt._billing_blocks.update(
            model.id
            for model in {
                item.id: item
                for item in rebuilt.discovered_models + rebuilt.all_models()
            }.values()
            if model.requires_paid_confirmation
        )
        registry[provider_id] = rebuilt
        return current

    def _save_provider_snapshot_locked(
        self,
        provider_id: str,
        provider: Provider,
        provider_path: Path,
    ) -> None:
        """Write a detached snapshot under the shared filesystem lock."""
        if self._is_ephemeral_provider(provider_id, provider):
            return
        with get_sync_path_lock(provider_path):
            self._save_provider_snapshot(
                provider_id,
                provider,
                provider_path=provider_path,
            )

    async def _restore_latest_snapshot(
        self,
        provider_id: str,
        provider_path: Path,
    ) -> None:
        """Rewrite the on-disk snapshot from the live provider state.

        Compensates a detached write that lost the revision/generation
        race: without the rewrite, the stale snapshot stays on disk and
        the concurrent winning update is silently swallowed on the next
        restart.  When the provider was removed mid-flight, the stale
        write already resurrected its file -- delete it instead, or the
        removed provider would come back on the next startup glob.
        """
        latest = await run_sync_io(self.get_provider, provider_id)
        if latest is None:
            await run_sync_io(
                self._remove_orphan_snapshot,
                provider_path,
            )
            return
        await run_sync_io(
            self._save_provider_snapshot_locked,
            provider_id,
            latest.configuration_snapshot(),
            provider_path,
        )

    @staticmethod
    def _remove_orphan_snapshot(provider_path: Path) -> None:
        """Delete a snapshot written for a since-removed provider."""
        with get_sync_path_lock(provider_path):
            try:
                provider_path.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "Failed to remove orphan provider snapshot at %s",
                    provider_path,
                )

    def _merge_provider_snapshot(
        self,
        provider_id: str,
        result: Provider,
        update_kind: PluginUpdateKind,
        *,
        model_id: str | None,
        fields: set[str] | None,
    ) -> Provider:
        """Merge an operation result into the current provider snapshot."""
        current = self.get_provider(provider_id)
        if current is None or current is result:
            return result.configuration_snapshot()
        latest = current.configuration_snapshot()
        if update_kind == "replace":
            snapshot = result.configuration_snapshot()
            snapshot.removed_model_ids = list(current.removed_model_ids)
            return snapshot
        if update_kind == "config":
            for field in fields or set():
                if field in latest.__class__.model_fields:
                    setattr(latest, field, getattr(result, field))
            if _CONNECTION_CONFIG_FIELDS.intersection(fields or set()):
                self._reset_model_availability(latest)
                invalidate_api_metadata(latest)
            return latest
        if update_kind == "discovery":
            latest.discovered_models = [
                model.model_copy(deep=True)
                for model in result.discovered_models
            ]
            latest.models_last_synced_at = result.models_last_synced_at
            latest.models_last_sync_error = result.models_last_sync_error
            latest.models_syncing = result.models_syncing
            for model in result.all_models():
                self._copy_model_fields(
                    latest,
                    result,
                    model.id,
                    _DISCOVERY_MODEL_FIELDS,
                )
            return latest
        return self._merge_plugin_model_update(
            latest,
            result,
            update_kind=update_kind,
            model_id=model_id,
            fields=fields,
        )

    async def register_plugin_provider_async(
        self,
        provider_id: str,
        provider_class,
        label: str,
        base_url: str,
        *,
        metadata: Dict,
        persist_migrations: bool = True,
    ) -> None:
        """Register a plugin provider without blocking the event loop."""
        provider_key = self._ensure_plugin_provider_id_available(provider_id)
        provider_path = await self._provider_path_for_kind_async(
            "plugin",
            provider_id,
        )
        revision = self._bump_provider_revision(provider_key)
        lock = self._provider_save_locks.setdefault(
            provider_key,
            asyncio.Lock(),
        )
        async with lock:
            registration = await run_sync_io(
                self._prepare_plugin_registration,
                provider_id,
                provider_class,
                label,
                base_url,
                metadata=metadata,
                saved_config_path=provider_path,
                persist_migrations=persist_migrations,
            )
            if revision != self._provider_revision(provider_key):
                return
            self.plugin_providers[provider_key] = registration

    def _prepare_plugin_registration(
        self,
        provider_id: str,
        provider_class,
        label: str,
        base_url: str,
        *,
        metadata: Dict,
        saved_config_path: Path,
        persist_migrations: bool,
    ) -> dict:
        """Restore provider settings and optionally save the migrated snapshot."""
        default_models = []
        if hasattr(provider_class, "get_default_models"):
            try:
                default_models = provider_class.get_default_models()
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.warning(
                    f"Failed to get default models for {provider_id}: {exc}",
                )
        provider_info = provider_class(
            id=provider_id,
            name=label,
            base_url=base_url,
            api_key="",
            chat_model=metadata.get("chat_model", "OpenAIChatModel"),
            models=default_models,
            is_custom=False,
            require_api_key=metadata.get("require_api_key", True),
            is_local=metadata.get("is_local", False),
            support_model_discovery=metadata.get(
                "support_model_discovery",
                False,
            ),
            meta=metadata.get("meta", {}),
        )
        if saved_config_path.exists():
            try:
                with open(saved_config_path, "r", encoding="utf-8") as handle:
                    snapshot = json.load(handle)
                snapshot_migrated = migrate_provider_snapshot(snapshot)
                saved_config = decrypt_dict_fields(
                    snapshot,
                    PROVIDER_SECRET_FIELDS,
                )
                self._restore_provider_config(
                    provider_info,
                    provider_class.model_validate(saved_config),
                )
                if snapshot_migrated and persist_migrations:
                    provider_persistence.write_snapshot_payload(
                        snapshot,
                        saved_config_path,
                    )
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.warning(
                    f"Failed to load saved config for {provider_id}: {exc}",
                )
        return {"info": provider_info, "class": provider_class}

    def _save_provider_snapshot(
        self,
        provider_id: str,
        provider: Provider,
        *,
        provider_path: Path | None = None,
    ) -> None:
        """Serialize and atomically write a provider snapshot."""
        if self._is_ephemeral_provider(provider_id, provider):
            return
        if provider_path is None:
            provider_path = self._provider_config_path(
                provider_id,
                provider.id,
            )
        provider_persistence.write_provider_snapshot(
            provider,
            provider_path,
        )

    def _provider_config_path(
        self,
        provider_id: str,
        file_provider_id: str | None = None,
    ) -> Path:
        """Return the canonical persisted path for one provider."""
        provider_id = self._normalize_provider_id(provider_id)
        if provider_id in self.plugin_providers:
            storage_kind: ProviderStorageKind = "plugin"
        elif provider_id in self.builtin_providers:
            storage_kind = "builtin"
        else:
            storage_kind = "custom"
        return self._provider_path_for_kind(
            storage_kind,
            file_provider_id or provider_id,
        )

    async def _provider_config_path_async(
        self,
        provider_id: str,
        file_provider_id: str | None = None,
    ) -> Path:
        """Resolve and cache a provider path without blocking the loop."""
        provider_id = self._normalize_provider_id(provider_id)
        if provider_id in self.plugin_providers:
            storage_kind: ProviderStorageKind = "plugin"
        elif provider_id in self.builtin_providers:
            storage_kind = "builtin"
        else:
            storage_kind = "custom"
        return await self._provider_path_for_kind_async(
            storage_kind,
            file_provider_id or provider_id,
        )

    async def _provider_path_for_kind_async(
        self,
        storage_kind: ProviderStorageKind,
        provider_id: str,
    ) -> Path:
        """Resolve one provider path without blocking the event loop."""
        provider_key = self._normalize_provider_id(provider_id)
        storage_key = (storage_kind, provider_key)
        tracked_path = self._provider_storage_paths.get(storage_key)
        if tracked_path is not None:
            return tracked_path

        provider_dir = {
            "builtin": self.builtin_path,
            "custom": self.custom_path,
            "plugin": self.plugin_path,
        }[storage_kind]
        provider_path = await run_sync_io(
            self._safe_provider_path,
            provider_dir,
            provider_key,
        )
        self._provider_storage_paths[storage_key] = provider_path
        return provider_path

    def _provider_path_for_kind(
        self,
        storage_kind: ProviderStorageKind,
        provider_id: str,
    ) -> Path:
        """Resolve one provider identity to a stable persisted path."""
        provider_key = self._normalize_provider_id(provider_id)
        storage_key = (storage_kind, provider_key)
        tracked_path = self._provider_storage_paths.get(storage_key)
        if tracked_path is not None:
            return tracked_path

        provider_dir = {
            "builtin": self.builtin_path,
            "custom": self.custom_path,
            "plugin": self.plugin_path,
        }[storage_kind]
        provider_path = self._safe_provider_path(
            provider_dir,
            provider_key,
        )
        self._provider_storage_paths[storage_key] = provider_path
        return provider_path

    def _index_provider_storage_paths(self) -> None:
        """Index legacy provider filenames before async operations begin."""
        provider_dirs: tuple[tuple[ProviderStorageKind, Path], ...] = (
            ("builtin", self.builtin_path),
            ("custom", self.custom_path),
            ("plugin", self.plugin_path),
        )
        for storage_kind, provider_dir in provider_dirs:
            provider_files = sorted(
                provider_dir.glob("*.json"),
                key=lambda path: (
                    self._normalize_provider_id(path.stem),
                    path.name,
                ),
            )
            for provider_path in provider_files:
                self._remember_provider_path(
                    storage_kind,
                    provider_path.stem,
                    provider_path,
                )

    def _remember_provider_path(
        self,
        storage_kind: ProviderStorageKind,
        provider_id: str,
        provider_path: Path,
    ) -> bool:
        """Track a loaded legacy path without replacing an earlier choice."""
        provider_key = self._normalize_provider_id(provider_id)
        storage_key = (storage_kind, provider_key)
        tracked_path = self._provider_storage_paths.get(storage_key)
        if tracked_path is None:
            self._provider_storage_paths[storage_key] = provider_path
            return True
        if tracked_path == provider_path:
            return True
        logger.warning(
            f"Ignoring provider file {provider_path} because identity "
            f"'{provider_key}' already uses {tracked_path}.",
        )
        return False

    @staticmethod
    def _safe_provider_path(provider_dir: Path, provider_id: str) -> Path:
        """Keep a provider snapshot inside its designated directory."""
        provider_path = provider_dir / f"{provider_id}.json"
        if provider_path.parent.resolve() != provider_dir.resolve():
            raise ProviderError(
                message=f"Provider ID '{provider_id}' escapes its storage.",
            )
        return provider_path

    def load_provider(
        self,
        provider_id: str,
        is_builtin: bool = False,
        *,
        provider_path: Path | None = None,
    ) -> Provider | None:
        """Load a provider configuration from disk.

        Encrypted fields are transparently decrypted.  If a legacy
        plaintext ``api_key`` is detected it is re-encrypted in place.
        """
        storage_kind: ProviderStorageKind = (
            "builtin" if is_builtin else "custom"
        )
        if provider_path is None:
            provider_path = self._provider_path_for_kind(
                storage_kind,
                provider_id,
            )
        if not provider_path.exists():
            return None
        try:
            with open(provider_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            needs_rewrite = migrate_provider_snapshot(data)
            needs_rewrite = (
                self._maybe_migrate_plaintext(
                    data,
                    PROVIDER_SECRET_FIELDS,
                )
                or needs_rewrite
            )
            data = decrypt_dict_fields(data, PROVIDER_SECRET_FIELDS)
            if storage_kind == "custom" and not data.get("is_custom"):
                data["is_custom"] = True
                needs_rewrite = True
            provider = self._provider_from_data(data)
            provider.models_syncing = False
            if not self._remember_provider_path(
                storage_kind,
                provider.id,
                provider_path,
            ):
                return None

            if needs_rewrite:
                try:
                    self._save_provider(
                        provider,
                        is_builtin=is_builtin,
                        skip_if_exists=False,
                    )
                except Exception as enc_err:
                    logger.debug(
                        "Deferred plaintext->encrypted migration"
                        " for provider '%s': %s",
                        provider_id,
                        enc_err,
                    )

            return provider
        except Exception as e:
            logger.warning(
                "Failed to load provider '%s' from %s: %s",
                provider_id,
                provider_path,
                e,
            )
            return None

    @staticmethod
    def _maybe_migrate_plaintext(
        data: dict,
        secret_fields: frozenset[str],
    ) -> bool:
        """Return ``True`` when *data* contains plaintext secret fields
        that should be re-encrypted on disk."""
        for field in secret_fields:
            value = data.get(field)
            if isinstance(value, str) and value and not is_encrypted(value):
                return True
        return False

    def _provider_from_data(self, data: Dict) -> Provider:
        """Deserialize provider data to a concrete provider type."""
        provider_id = str(data.get("id", ""))
        chat_model = str(data.get("chat_model", ""))

        builtin = self.builtin_providers.get(provider_id)
        if (
            builtin is not None
            and not data.get(f"is_custom")
            and chat_model == builtin.chat_model
        ):
            return type(builtin).model_validate(data)

        if (
            data.get("is_custom")
            and data.get("decision_protocol") == "systemone"
        ):
            try:
                url = urlsplit(str(data.get("base_url") or "").strip())
            except ValueError as exc:
                raise InvalidSystemOneURL() from exc
            if url.scheme not in {"http", "https"} or not url.hostname:
                raise InvalidSystemOneURL()
            data = {**data, "chat_model": "", "require_api_key": True}
            provider_type = TypeSafeProvider
        elif provider_id == "openrouter":
            provider_type = OpenRouterProvider
        elif provider_id == "anthropic" or chat_model == "AnthropicChatModel":
            provider_type = AnthropicProvider
        elif provider_id == "gemini" or chat_model == "GeminiChatModel":
            provider_type = GeminiProvider
        elif provider_id == "dashscope" or chat_model == "DashScopeChatModel":
            provider_type = DashScopeProvider
        elif provider_id == "ollama":
            provider_type = OllamaProvider
        elif chat_model == "OpenAIResponseModel":
            provider_type = OpenAIResponseProvider
        else:
            provider_type = OpenAIProvider
        provider = provider_type.model_validate(data)
        apply_custom_discovery_policy(provider)
        return provider

    def _invalid_default_types(
        self,
        provider_id: str,
        provider: Provider | None,
    ) -> Iterator[ModelType]:
        for model_type, slot in self.default_models.items():
            if (
                slot is None
                or self._normalize_provider_id(slot.provider_id) != provider_id
            ):
                continue
            model = provider.get_model_info(slot.model) if provider else None
            if (
                not provider
                or not provider.enabled
                or not model
                or model.model_type != model_type
            ):
                yield model_type

    async def clear_invalid_default_models(
        self,
        provider_id: str,
        provider: Provider | None,
    ) -> None:
        for model_type in self._invalid_default_types(provider_id, provider):
            await self.clear_active_model_async(
                provider_id,
                model_type=model_type,
            )

    def _default_model_path(self, model_type: ModelType) -> Path:
        filename = (
            "active_model.json"
            if model_type == "chat"
            else f"default_{model_type}_model.json"
        )
        return self.root_path / filename

    def save_active_model(
        self,
        active_model: ModelSlotConfig,
        model_type: ModelType = "chat",
    ):
        """Atomically save the active provider/model configuration."""
        active_path = self._default_model_path(model_type)
        fd, temp_name = tempfile.mkstemp(
            prefix=".active_model.",
            suffix=".tmp",
            dir=self.root_path,
            text=True,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(
                    active_model.model_dump(),
                    handle,
                    ensure_ascii=False,
                    indent=2,
                )
                handle.flush()
                os.fsync(handle.fileno())
            provider_persistence.replace_with_retry(
                temp_name,
                str(active_path),
            )
            try:
                os.chmod(active_path, 0o600)
            except OSError:
                pass
        finally:
            if os.path.exists(temp_name):
                try:
                    os.remove(temp_name)
                except OSError:
                    pass

    async def save_active_model_async(
        self,
        active_model: ModelSlotConfig,
        model_type: ModelType = "chat",
    ) -> None:
        """Persist and commit the active model as one transaction."""
        lock = self._provider_save_locks.setdefault(
            f"__default_model_{model_type}__",
            asyncio.Lock(),
        )
        snapshot = active_model.model_copy(deep=True)

        async def save_and_commit() -> None:
            async with lock:
                await run_sync_io(self.save_active_model, snapshot, model_type)
                self.default_models[model_type] = snapshot

        await run_async_to_completion(save_and_commit())

    async def clear_active_model_async(
        self,
        provider_id: str | None = None,
        *,
        model_type: ModelType = "chat",
        model_id: str | None = None,
    ) -> bool:
        """Clear the active model without blocking the event loop."""
        if provider_id is not None:
            provider_id = self._normalize_provider_id(provider_id)
        lock = self._provider_save_locks.setdefault(
            f"__default_model_{model_type}__",
            asyncio.Lock(),
        )

        async def clear_model() -> bool:
            async with lock:
                slot = self.default_models[model_type]
                if slot is None:
                    return False
                if (
                    provider_id is not None
                    and self._normalize_provider_id(
                        slot.provider_id,
                    )
                    != provider_id
                ):
                    return False
                if model_id is not None and slot.model != model_id:
                    return False
                active_path = self._default_model_path(model_type)
                await run_sync_io(active_path.unlink, missing_ok=True)
                self.default_models[model_type] = None
                return True

        return await run_async_to_completion(clear_model())

    def load_active_model(
        self,
        model_type: ModelType = "chat",
    ) -> ModelSlotConfig | None:
        """Load the active provider/model configuration from disk."""
        active_path = self._default_model_path(model_type)
        if not active_path.exists():
            return None
        try:
            with open(active_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return ModelSlotConfig.model_validate(data)
        except Exception:
            return None

    def _migrate_copaw_config(self) -> None:
        """Keep legacy model selections and move local provider settings."""
        for model_type, slot in self.default_models.items():
            if slot is not None and slot.provider_id == "copaw-local":
                slot.provider_id = "qwenpaw-local"
                self.save_active_model(slot, model_type=model_type)

        try:
            self._migrate_local_provider_snapshots()
        except (OSError, ValueError, TypeError):
            logger.exception("Could not migrate local provider settings")

    def _migrate_local_provider_snapshots(self) -> None:
        sources = [
            source
            for name in ("qwenpaw-local", "copaw-local")
            if (source := self.builtin_path / f"{name}.json").is_file()
        ]
        if not sources:
            return

        target = self.plugin_path / "qwenpaw-local.json"
        with get_sync_path_lock(target):
            if target.exists():
                return

            payload: dict[str, Any] = {}
            migrated = []
            # The legacy CoPaw settings take precedence when both exist.
            for source in sources:
                try:
                    snapshot = json.loads(source.read_text(encoding="utf-8"))
                    if not isinstance(snapshot, dict):
                        raise ValueError("Provider snapshot must be an object")
                    migrate_provider_snapshot(snapshot)
                    merged = {**payload, **snapshot, "id": "qwenpaw-local"}
                    merged.setdefault("name", _LEGACY_LOCAL_PROVIDER_NAME)
                    OpenAIProvider.model_validate(merged)
                except (OSError, ValueError, TypeError):
                    logger.exception(
                        "Could not migrate local provider snapshot %s",
                        source,
                    )
                    continue
                payload = merged
                migrated.append(source)

            if not migrated:
                return
            provider_persistence.write_snapshot_payload(
                encrypt_dict_fields(payload, PROVIDER_SECRET_FIELDS),
                target,
            )
            for source in migrated:
                source.unlink()

    def _migrate_legacy_providers(self):
        """Migrate from legacy providers.json format to the new structure."""
        # Derive from the instance path (root_path = SECRET_DIR /
        # "providers") so test isolation only needs to patch the
        # manager's SECRET_DIR, never this module.
        legacy_path = self.root_path.parent / "providers.json"
        if legacy_path.exists() and legacy_path.is_file():
            with open(legacy_path, "r", encoding="utf-8") as f:
                legacy_data = json.load(f)
            builtin_providers = legacy_data.get("providers", {})
            custom_providers = legacy_data.get("custom_providers", {})
            active_model = legacy_data.get("active_llm", {})
            # Migrate built-in providers
            for provider_id, config in builtin_providers.items():
                if provider_id in {"qwenpaw-local", "copaw-local"}:
                    target = self.plugin_path / "qwenpaw-local.json"
                    with get_sync_path_lock(target):
                        if not target.exists():
                            provider = OpenAIProvider(
                                **{
                                    "name": _LEGACY_LOCAL_PROVIDER_NAME,
                                    "is_local": True,
                                    "require_api_key": False,
                                    **config,
                                    "id": "qwenpaw-local",
                                },
                            )
                            provider_persistence.write_provider_snapshot(
                                provider,
                                target,
                            )
                    continue
                provider = self.get_provider(provider_id)
                if provider is None and provider_id == f"github-models":
                    provider = OpenAIProvider(
                        id=provider_id,
                        name=f"GitHub Models",
                        base_url=f"https://models.github.ai/inference",
                        is_custom=True,
                    )
                    self.custom_providers[provider_id] = provider
                if not provider:
                    logger.warning(
                        "Legacy provider '%s' not found in"
                        " registry, skipping migration for this provider.",
                        provider_id,
                    )
                    continue
                if "api_key" in config:
                    provider.api_key = config["api_key"]
                if "extra_models" in config:
                    provider.extra_models = [
                        ModelInfo.model_validate(model)
                        for model in config["extra_models"]
                    ]
                if not provider.freeze_url and "base_url" in config:
                    provider.base_url = config["base_url"]
                self._save_provider(
                    provider,
                    is_builtin=not provider.is_custom,
                )
            self._migrate_legacy_custom_providers(custom_providers)
            self._migrate_legacy_active_model(active_model)
            # Remove legacy file after migration
            try:
                os.remove(legacy_path)
            except Exception:
                logger.warning(
                    "Failed to remove legacy providers.json after migration.",
                )

    def _migrate_legacy_custom_providers(
        self,
        custom_providers: dict,
    ) -> None:
        """Persist custom providers from the legacy configuration."""
        for provider_id, data in custom_providers.items():
            payload = {
                "id": provider_id,
                "name": data.get("name", provider_id),
                "base_url": data.get("base_url", ""),
                "api_key": data.get("api_key", ""),
                "chat_model": data.get("chat_model", "OpenAIChatModel"),
                "extra_models": data.get("models", []),
                "is_custom": True,
            }
            custom_provider = self._provider_from_data(payload)
            self._save_provider(custom_provider, is_builtin=False)

    def _migrate_legacy_active_model(self, active_model: dict) -> None:
        """Persist the active model from the legacy configuration."""
        if not active_model:
            return
        try:
            if active_model.get("provider_id") == "copaw-local":
                active_model["provider_id"] = "qwenpaw-local"
            migrated = ModelSlotConfig.model_validate(active_model)
            self.active_model = migrated
            self.save_active_model(migrated)
        except Exception:
            logger.warning(
                "Failed to migrate active model, using default.",
            )

    def _migrate_github_models(self) -> None:
        """Move an existing retired builtin to custom storage once."""
        provider_id = f"github-models"
        source = self._provider_path_for_kind(f"builtin", provider_id)
        target = self._provider_path_for_kind(f"custom", provider_id)
        if not source.exists():
            return
        if target.exists():
            return
        provider = self.load_provider(provider_id, is_builtin=True)
        if provider is None:
            return
        provider.is_custom = True
        provider.freeze_url = False
        self._save_provider(provider, is_builtin=False, skip_if_exists=False)
        source.unlink()

    def _init_from_storage(self):
        """Initialize all providers and active model from disk storage."""
        for builtin in self.builtin_providers.values():
            provider = self.load_provider(builtin.id, is_builtin=True)
            if provider:
                self._restore_provider_config(builtin, provider)
        self._migrate_github_models()
        # Load custom providers
        provider_files = sorted(
            self.custom_path.glob("*.json"),
            key=lambda path: (
                self._normalize_provider_id(path.stem),
                path.name,
            ),
        )
        for provider_file in provider_files:
            provider = self.load_provider(
                provider_file.stem,
                is_builtin=False,
                provider_path=provider_file,
            )
            if provider:
                provider_key = self._normalize_provider_id(provider.id)
                if provider_key in self.custom_providers:
                    logger.warning(
                        f"Ignoring provider file {provider_file} because "
                        f"identity '{provider_key}' is already loaded.",
                    )
                    continue
                self.custom_providers[provider_key] = provider
        # Load active model config
        for model_type in self.default_models:
            self.default_models[model_type] = self.load_active_model(
                model_type,
            )

        # Migrate copaw-local to qwenpaw-local for backwards compatibility
        self._migrate_copaw_config()

    @staticmethod
    def _restore_provider_config(
        declared: ProviderInfo,
        provider: ProviderInfo,
    ) -> None:
        """Restore saved settings and retain declared provider metadata."""
        if not declared.freeze_url:
            declared.base_url = provider.base_url
        if f"enabled" in provider.model_fields_set:
            declared.enabled = provider.enabled
        declared.api_key = provider.api_key
        if provider.auth_mode != "api_key":
            declared.auth_mode = provider.auth_mode
        if provider.custom_headers:
            declared.custom_headers = provider.custom_headers
        if hasattr(declared, "max_inline_media_bytes"):
            declared.max_inline_media_bytes = provider.max_inline_media_bytes

        declared_model_ids = {model.id for model in declared.models}
        declared.extra_models = [
            model
            for model in provider.extra_models
            + [item for item in provider.models if item.source == f"user"]
            if model.id not in declared_model_ids
        ]
        declared.discovered_models = list(provider.discovered_models)
        declared.models_last_synced_at = provider.models_last_synced_at
        declared.models_last_sync_error = provider.models_last_sync_error
        declared.models_syncing = False
        declared.seen_model_ids = list(provider.seen_model_ids)
        declared.hidden_model_ids = list(provider.hidden_model_ids)
        declared.removed_model_ids = list(provider.removed_model_ids)
        declared.generate_kwargs.update(provider.generate_kwargs)

        # Catalog model metadata is authoritative. Persisted model state can
        # contain an older is_free value from before the catalog was updated.
        catalog_free_flags = {
            model.id: model.is_free for model in declared.models
        }

        stored_model_config = {
            model.id: serialize_model_state(model) for model in provider.models
        }
        for model in provider.extra_models:
            if model.id in declared_model_ids:
                stored_model_config.setdefault(
                    model.id,
                    serialize_model_state(model),
                )
        for model in declared.models:
            config = stored_model_config.get(model.id)
            if config:
                restore_model_state(model, config)
            if model.id in catalog_free_flags:
                model.is_free = catalog_free_flags[model.id]
