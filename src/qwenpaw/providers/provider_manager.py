# -*- coding: utf-8 -*-
"""A Manager class to handle all providers, including built-in and custom ones.
It provides a unified interface to manage providers, such as listing available
providers, adding/removing custom providers, and fetching provider details."""

# pylint: disable=unused-import

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, get_args

from agentscope.model import ChatModelBase

from qwenpaw.exceptions import ModelNotFoundException

from ..config.config import ModelSlotConfig, ModelType
from ..constant import EnvVarLoader, SECRET_DIR
from ..exceptions import ModelAdditionError, ProviderError
from ..utils.logging import sanitize_log_value
from ..utils.io_utils import (
    get_sync_path_lock,
    run_async_to_completion,
    run_sync_io,
)
from .model_sync import invalidate_api_metadata
from .provider import (
    ModelInfo,
    Provider,
    ProviderInfo,
    provider_identity_key,
    validate_custom_provider_id,
)
from . import provider_catalog as _provider_catalog
from .hub_managed import (
    PROVIDER_ID,
    hub_mode,
    managed_provider,
    managed_slot,
)
from . import hub_model_selection
from . import model_catalog
from .capability_baseline import ExpectedCapabilityRegistry
from .provider_catalog import (
    BUILTIN_PROVIDERS,
    BUILTIN_PROVIDER_CATALOG_KEYS,
)
from .provider_manager_discovery import ProviderManagerDiscoveryMixin
from .provider_manager_persistence import (
    ProviderManagerPersistenceMixin,
)
from .provider_update_fields import (
    AVAILABILITY_MODEL_FIELDS as _AVAILABILITY_MODEL_FIELDS,
    CAPABILITY_MODEL_FIELDS as _CAPABILITY_MODEL_FIELDS,
    CONNECTION_CONFIG_FIELDS as _CONNECTION_CONFIG_FIELDS,
    PluginUpdateKind,
)
from .plugin_provider_registry import PluginProviderRegistry
from .provider_annotations import ProviderAnnotationService
from .realtime_voice import (
    EffectiveRealtimeVoiceConfig,
    RealtimeProviderRegistration,
    RealtimeVoiceModelConfig,
)

logger = logging.getLogger(__name__)


# Preserve the catalog constants historically exported by this module.
for _catalog_name in _provider_catalog.__all__:
    globals()[_catalog_name] = getattr(_provider_catalog, _catalog_name)

# Keep static analyzers and existing public imports compatible with the
# historical provider_manager module surface.
KIMI_CODINGPLAN_MODELS = _provider_catalog.KIMI_CODINGPLAN_MODELS
KIMI_MODELS = _provider_catalog.KIMI_MODELS
MIMO_TOKENPLAN_MODELS = _provider_catalog.MIMO_TOKENPLAN_MODELS
OPENCODE_MODELS = _provider_catalog.OPENCODE_MODELS
PROVIDER_KIMI_CN = _provider_catalog.PROVIDER_KIMI_CN
PROVIDER_KIMI_CODINGPLAN = _provider_catalog.PROVIDER_KIMI_CODINGPLAN
PROVIDER_KIMI_INTL = _provider_catalog.PROVIDER_KIMI_INTL
PROVIDER_MIMO_TOKENPLAN = _provider_catalog.PROVIDER_MIMO_TOKENPLAN
PROVIDER_OPENCODE = _provider_catalog.PROVIDER_OPENCODE
PROVIDER_SILICONFLOW_CN = _provider_catalog.PROVIDER_SILICONFLOW_CN
PROVIDER_SILICONFLOW_INTL = _provider_catalog.PROVIDER_SILICONFLOW_INTL
PROVIDER_VOLCENGINE_CN = _provider_catalog.PROVIDER_VOLCENGINE_CN
PROVIDER_VOLCENGINE_CN_CODINGPLAN = (
    _provider_catalog.PROVIDER_VOLCENGINE_CN_CODINGPLAN
)
VOLCENGINE_CODINGPLAN_MODELS = _provider_catalog.VOLCENGINE_CODINGPLAN_MODELS
VOLCENGINE_MODELS = _provider_catalog.VOLCENGINE_MODELS

# The fields that identify the endpoint a capability declaration was
# verified against: the gateway behind the URL, and the request protocol
# the chat model class selects.
_ENDPOINT_CHANGE_FIELDS = frozenset({"base_url", "chat_model"})


class ProviderManager(
    ProviderManagerDiscoveryMixin,
    ProviderManagerPersistenceMixin,
):  # pylint: disable=too-many-public-methods
    """A manager class to handle all providers,
    including built-in and custom ones."""

    _instance = None

    def __init__(self) -> None:
        # Initialize provider manager, load providers from registry and store
        # any necessary state (e.g., cached models).
        self.builtin_providers: Dict[str, Provider] = {}
        self.custom_providers: Dict[str, Provider] = {}
        self.plugin_providers: Dict[str, Dict] = {}  # Plugin providers
        self.default_models: dict[
            ModelType,
            ModelSlotConfig | None,
        ] = dict.fromkeys(get_args(ModelType))
        self.active_realtime_model: ModelSlotConfig | None = None
        self.active_voice_router_model: ModelSlotConfig | None = None
        self._realtime_voice_registrations: Dict[
            str,
            RealtimeProviderRegistration,
        ] = {}
        self._provider_save_locks: dict[str, asyncio.Lock] = {}
        self._discovery_generations: dict[str, int] = {}
        self._provider_revisions: dict[str, int] = {}
        self._provider_storage_paths: dict[tuple[str, str], Path] = {}
        self.root_path = SECRET_DIR / "providers"
        self.builtin_path = self.root_path / "builtin"
        self.custom_path = self.root_path / "custom"
        self.plugin_path = self.root_path / "plugin"  # Plugin provider configs
        self._plugin_registry = PluginProviderRegistry(self)
        first_run = (
            not self.root_path.exists()
            and not (SECRET_DIR / f"providers.json").exists()
        )
        self._prepare_disk_storage()
        self._index_provider_storage_paths()
        self._init_builtins()
        try:
            self._migrate_legacy_providers()
        except Exception as e:
            logger.warning("Failed to migrate legacy providers: %s", e)
        self._init_from_storage()
        if first_run:
            self._initialize_free_models()
        self._capability_registry = ExpectedCapabilityRegistry()
        self._apply_default_annotations()

    def _initialize_free_models(self) -> None:
        """Select starter models once, without changing existing installs."""
        provider = self.builtin_providers[f"kilo"]
        names = {
            f"openrouter/free": f"OpenRouter - Free",
            f"kilo-auto/free": f"Kilo Auto (Free Router)",
        }
        provider.enabled = True
        starter_models = [
            model.model_copy(
                update={
                    f"name": names[model.id],
                    f"source": f"user",
                    f"auto_enabled": True,
                },
                deep=True,
            )
            for model in provider.models
            if model.id in names
        ]
        provider.models = [
            model for model in provider.models if model.id not in names
        ] + starter_models
        self._save_provider(provider, is_builtin=True)
        self.active_model = ModelSlotConfig(
            provider_id=f"kilo",
            model=f"kilo-auto/free",
        )
        self.save_active_model(self.active_model)

    def _prepare_disk_storage(self):
        """Prepare directory structure"""
        for path in [
            self.root_path,
            self.builtin_path,
            self.custom_path,
            self.plugin_path,
        ]:
            path.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(path, 0o700)  # Restrict permissions for security
            except Exception:
                pass

    def _init_builtins(self):
        """Register the ordered built-in provider catalog."""
        catalog = model_catalog.load_model_catalog(defaults_only=True)
        for provider in BUILTIN_PROVIDERS:
            builtin = provider.configuration_snapshot()
            catalog_key = BUILTIN_PROVIDER_CATALOG_KEYS.get(provider.id)
            if catalog_key is not None:
                builtin.models = [
                    model.model_copy(deep=True)
                    for model in catalog.get(catalog_key, builtin.models)
                ]
            self._add_builtin(builtin)

    def _add_builtin(self, provider: Provider):
        # Built-in definitions may reuse model lists across regional variants.
        # Each manager instance needs independent model objects for persisted
        # overrides and discovery metadata.
        provider_key = self._normalize_provider_id(provider.id)
        self.builtin_providers[
            provider_key
        ] = provider.configuration_snapshot()

    async def list_provider_info(
        self,
        include_unselected_models: bool = False,
    ) -> List[ProviderInfo]:
        """List provider metadata, optionally including stored model defaults."""
        providers = [
            *self.builtin_providers.values(),
            *self.custom_providers.values(),
        ]
        tasks = [
            provider.get_info(
                include_candidates=False,
                include_unselected_models=include_unselected_models,
            )
            for provider in providers
        ]
        provider_infos = await asyncio.gather(*tasks)
        if hub_mode():
            try:
                provider = await run_sync_io(self.get_provider, PROVIDER_ID)
                hub_info = await provider.get_info(
                    include_unselected_models=include_unselected_models,
                )
            except ProviderError:
                hub_info = ProviderInfo(
                    id=PROVIDER_ID,
                    name="Hub",
                    require_api_key=False,
                    models_last_sync_error=(
                        "Organization model directory unavailable; "
                        "contact admin"
                    ),
                )
            provider_infos.insert(0, hub_info)
        return [
            self._with_realtime_voice_capability(info)
            for info in (
                list(provider_infos)
                + self._plugin_registry.list_provider_infos()
            )
        ]

    async def list_available_chat_models(
        self,
    ) -> tuple[tuple[ProviderInfo, ModelInfo], ...]:
        """Project configured chat models using the runtime provider policy."""
        providers = await self.list_provider_info()

        def collect() -> tuple[tuple[ProviderInfo, ModelInfo], ...]:
            result = {}
            for info in providers:
                if not info.enabled or not (info.models or info.extra_models):
                    continue
                try:
                    provider = self.get_provider(info.id)
                except ProviderError:
                    # A Hub refresh can fail after the metadata read.
                    continue
                if provider is None:
                    continue
                excluded = set(info.hidden_model_ids) | set(
                    info.removed_model_ids,
                )
                for model in (*info.models, *info.extra_models):
                    if (
                        model.model_type == "chat"
                        and model.id not in excluded
                        and provider.model_available(model)
                    ):
                        result[(info.id, model.id)] = (info, model)
            return tuple(result.values())

        return await run_sync_io(collect)

    @staticmethod
    def _normalize_provider_id(provider_id: str) -> str:
        """Normalize provider ID for backward compatibility.

        Maps legacy 'copaw-local' to 'qwenpaw-local'.
        """
        provider_key = provider_identity_key(provider_id)
        if provider_key == "copaw-local":
            return "qwenpaw-local"
        return provider_key

    def get_provider(self, provider_id: str) -> Provider | None:
        """Resolve a provider, refreshing Hub metadata via synchronous I/O."""
        if hub_mode() and provider_id == PROVIDER_ID:
            provider = managed_provider()
            state = hub_model_selection.read_selection(
                self.root_path / f"hub-model-selection.json",
            )
            return hub_model_selection.apply_selection(
                provider,
                state,
                self.active_model,
            )
        # Return a provider instance by its ID. This will be used to create
        # chat model instances for the agent.
        # Normalize provider ID for backward compatibility
        provider_id = self._normalize_provider_id(provider_id)
        plugin_provider = self._plugin_registry.get_provider(provider_id)
        if plugin_provider is not None:
            return plugin_provider
        if provider_id in self.builtin_providers:
            return self.builtin_providers[provider_id]
        if provider_id in self.custom_providers:
            return self.custom_providers[provider_id]
        return None

    async def get_provider_info(self, provider_id: str) -> ProviderInfo | None:
        provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            return None
        return self._with_realtime_voice_capability(await provider.get_info())

    def _with_realtime_voice_capability(
        self,
        provider_info: ProviderInfo,
    ) -> ProviderInfo:
        registration = self._realtime_voice_registrations.get(provider_info.id)
        if registration is None:
            return provider_info
        return provider_info.model_copy(
            update={"realtime_voice": registration.public_capability()},
        )

    @property
    def active_model(self) -> ModelSlotConfig | None:
        return self.default_models["chat"]

    @active_model.setter
    def active_model(self, value: ModelSlotConfig | None) -> None:
        self.default_models["chat"] = value

    async def set_default_model(
        self,
        model_type: ModelType,
        slot: ModelSlotConfig | None,
    ) -> None:
        if slot is None:
            await self.clear_active_model_async(model_type=model_type)
        else:
            provider_id = self._normalize_provider_id(slot.provider_id)
            lock = self._provider_save_locks.setdefault(
                provider_id,
                asyncio.Lock(),
            )
            async with lock:
                await run_async_to_completion(
                    self.activate_model(
                        provider_id,
                        slot.model,
                        model_type=model_type,
                    ),
                )

    def get_active_model(self) -> ModelSlotConfig | None:
        """Resolve the active model; Hub resolution refreshes its catalog."""
        if (
            hub_mode()
            and self.active_model
            and self.active_model.provider_id == PROVIDER_ID
        ):
            return managed_slot(self.active_model)[0]
        return self.active_model

    def register_realtime_voice_provider(
        self,
        registration: RealtimeProviderRegistration,
    ) -> None:
        """Attach one typed realtime capability to an existing Provider."""
        provider_id = self._normalize_provider_id(registration.provider_id)
        current = self._realtime_voice_registrations.get(provider_id)
        if current is not None:
            if current == registration:
                return
            raise ValueError(
                f"Realtime provider already registered: {provider_id}",
            )
        provider = self.get_provider(provider_id)
        if provider is None:
            raise ValueError(f"Provider '{provider_id}' not found.")

        configured = {model.id: model for model in provider.realtime_models}
        provider.realtime_models = [
            configured.get(model.id, model.model_copy(deep=True))
            for model in registration.models
        ]
        for model in provider.realtime_models:
            self._validate_realtime_voice_model(registration, model)
        self._realtime_voice_registrations[provider_id] = registration

        active = self.active_realtime_model
        active_missing = (
            active is not None
            and self._normalize_provider_id(active.provider_id) == provider_id
            and all(
                model.id != active.model for model in provider.realtime_models
            )
        )
        if (active is None or active_missing) and provider.realtime_models:
            self.active_realtime_model = ModelSlotConfig(
                provider_id=provider_id,
                model=provider.realtime_models[0].id,
            )
            self.save_active_realtime_model(self.active_realtime_model)

    def get_realtime_voice_registration(
        self,
        provider_id: str,
    ) -> RealtimeProviderRegistration | None:
        return self._realtime_voice_registrations.get(
            self._normalize_provider_id(provider_id),
        )

    def list_realtime_voice_capabilities(self) -> list[dict[str, object]]:
        """Return sanitized Provider-owned realtime catalogs."""
        result: list[dict[str, object]] = []
        for (
            provider_id,
            registration,
        ) in self._realtime_voice_registrations.items():
            provider = self.get_provider(provider_id)
            if provider is None:
                continue
            result.append(
                {
                    "id": provider.id,
                    "label": provider.name,
                    "models": [
                        model.model_dump()
                        for model in provider.realtime_models
                    ],
                    **registration.public_capability().model_dump(),
                },
            )
        return result

    def get_active_realtime_model(self) -> ModelSlotConfig | None:
        return self.active_realtime_model

    def get_active_voice_router_model(self) -> ModelSlotConfig | None:
        return self.active_voice_router_model

    def get_realtime_voice_model(
        self,
        provider_id: str,
        model_id: str,
    ) -> RealtimeVoiceModelConfig | None:
        provider = self.get_provider(provider_id)
        registration = self.get_realtime_voice_registration(provider_id)
        if provider is None or registration is None:
            return None
        return next(
            (
                model
                for model in provider.realtime_models
                if model.id == model_id
            ),
            None,
        )

    @staticmethod
    def _validate_realtime_voice_model(
        registration: RealtimeProviderRegistration,
        model: RealtimeVoiceModelConfig,
    ) -> None:
        if model.region not in {region.id for region in registration.regions}:
            raise ValueError(
                f"Region '{model.region}' is not supported by the provider.",
            )
        if model.vad.mode not in registration.vad_modes:
            raise ValueError(
                f"VAD mode '{model.vad.mode}' is not supported by "
                "the provider.",
            )
        if model.realtime_model not in {
            option.id for option in registration.speech_models
        }:
            raise ValueError(
                f"Realtime model '{model.realtime_model}' is not supported by "
                "the provider.",
            )

    def resolve_realtime_voice_config(
        self,
        slot: ModelSlotConfig,
    ) -> EffectiveRealtimeVoiceConfig:
        registration = self.get_realtime_voice_registration(slot.provider_id)
        model = self.get_realtime_voice_model(slot.provider_id, slot.model)
        if registration is None or model is None:
            raise ValueError(
                f"Realtime model '{slot.provider_id}/{slot.model}' "
                "is unavailable.",
            )
        self._validate_realtime_voice_model(registration, model)
        return EffectiveRealtimeVoiceConfig.from_model(slot.provider_id, model)

    async def update_realtime_voice_model(
        self,
        provider_id: str,
        model_id: str,
        config: dict,
    ) -> RealtimeVoiceModelConfig:
        provider_id = self._normalize_provider_id(provider_id)
        editable_fields = {
            "region",
            "realtime_model",
            "endpoint",
            "voice",
            "language",
            "vad",
            "continuation_grace_ms",
            "presentation_capacity",
            "playback_timeout_seconds",
            "max_history_turns",
            "max_session_seconds",
        }
        unsupported = set(config) - editable_fields
        if unsupported:
            raise ValueError(
                "Unsupported realtime model fields: "
                + ", ".join(sorted(unsupported)),
            )
        registration = self.get_realtime_voice_registration(provider_id)
        if registration is None:
            raise ValueError(f"Provider '{provider_id}' has no realtime voice.")
        config_snapshot = dict(config)

        async def update(candidate: Provider) -> RealtimeVoiceModelConfig:
            current = next(
                (
                    model
                    for model in candidate.realtime_models
                    if model.id == model_id
                ),
                None,
            )
            if current is None:
                raise ValueError(
                    f"Realtime model '{provider_id}/{model_id}' not found.",
                )
            updated = RealtimeVoiceModelConfig.model_validate(
                {**current.model_dump(), **config_snapshot},
            )
            self._validate_realtime_voice_model(registration, updated)
            candidate.realtime_models = [
                updated if model.id == model_id else model
                for model in candidate.realtime_models
            ]
            return updated

        updated = await self._mutate_provider_async(provider_id, update)
        if updated is None:
            raise ValueError(f"Provider '{provider_id}' not found.")
        return updated

    def activate_realtime_model(self, provider_id: str, model_id: str) -> None:
        slot = ModelSlotConfig(
            provider_id=self._normalize_provider_id(provider_id),
            model=model_id,
        )
        self.resolve_realtime_voice_config(slot)
        self.active_realtime_model = slot
        self.save_active_realtime_model(slot)

    def activate_voice_router_model(
        self,
        provider_id: str,
        model_id: str,
    ) -> None:
        provider_id = self._normalize_provider_id(provider_id)
        provider = self.get_provider(provider_id)
        if provider is None:
            raise ValueError(f"Provider '{provider_id}' not found.")
        if not provider.has_model(model_id):
            raise ValueError(
                f"Model '{model_id}' not found in provider '{provider_id}'.",
            )
        slot = ModelSlotConfig(provider_id=provider_id, model=model_id)
        self.active_voice_router_model = slot
        self.save_active_voice_router_model(slot)

    def update_provider(self, provider_id: str, config: Dict) -> bool:
        # Update the configuration of a provider (e.g., base URL, API key).
        # This will be called when the user edits a provider's settings in the
        # UI. It should update the in-memory provider instance and persist the
        # changes to providers.json.
        # Normalize provider ID for backward compatibility
        provider_id = self._normalize_provider_id(provider_id)
        return self._update_provider_transaction(provider_id, config)

    async def update_provider_async(
        self,
        provider_id: str,
        config: Dict | Callable[[Provider], Dict],
    ) -> bool:
        """Persist changes, resolving state-dependent fields under the save lock."""
        provider_id = self._normalize_provider_id(provider_id)
        lock = self._provider_save_locks.setdefault(
            provider_id,
            asyncio.Lock(),
        )
        async with lock:
            return await run_async_to_completion(
                self._update_provider_async_locked(provider_id, config),
            )

    async def _update_provider_async_locked(
        self,
        provider_id: str,
        config: Dict | Callable[[Provider], Dict],
    ) -> bool:
        """Persist a detached update snapshot, then commit it in memory."""
        provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            return False
        if callable(config):
            config = config(provider)
            if not config:
                return True
        revision = self._provider_revision(provider_id)
        candidate = provider.configuration_snapshot()
        before_update = candidate.model_dump()
        candidate.update_config(config)
        changed_fields = {
            field
            for field in config
            if field in candidate.__class__.model_fields
            and before_update.get(field) != getattr(candidate, field)
        }
        self._reset_endpoint_capability_declarations(candidate, changed_fields)
        if candidate.is_custom:
            candidate = self._provider_from_data(candidate.model_dump())
        if _CONNECTION_CONFIG_FIELDS.intersection(changed_fields):
            self._reset_model_availability(candidate)
            invalidate_api_metadata(candidate)
            candidate.models_syncing = False

        provider_path = await self._provider_config_path_async(provider_id)
        await run_sync_io(
            self._save_provider_snapshot_locked,
            provider_id,
            candidate,
            provider_path,
        )

        if not self._is_current_provider(provider_id, provider, revision):
            # The provider changed while the snapshot was being written;
            # restore the disk state from the winning update instead of
            # leaving this stale snapshot to swallow it on next restart.
            await self._restore_latest_snapshot(provider_id, provider_path)
            return False
        current = await run_sync_io(self.get_provider, provider_id)
        if current is None:
            await self._restore_latest_snapshot(provider_id, provider_path)
            return False
        await self._commit_provider_snapshot(provider_id, candidate)
        if changed_fields:
            self._bump_provider_revision(provider_id)
        return True

    def _update_provider_transaction(
        self,
        provider_id: str,
        config: Dict,
        *,
        expected_provider: Provider | None = None,
        expected_revision: int | None = None,
    ) -> bool:
        """Update memory and disk under the shared provider path lock."""
        provider_path = self._provider_config_path(provider_id)
        with get_sync_path_lock(provider_path):
            provider = self.get_provider(provider_id)
            if provider is None:
                return False
            if (
                expected_revision is not None
                and not self._is_current_provider(
                    provider_id,
                    expected_provider or provider,
                    expected_revision,
                )
            ):
                return False
            candidate = provider.configuration_snapshot()
            self._merge_persisted_discovery_state(provider_id, candidate)
            before_update = candidate.model_dump()
            candidate.update_config(config)
            changed_fields = {
                field
                for field in config
                if field in candidate.__class__.model_fields
                and before_update.get(field) != getattr(candidate, field)
            }
            snapshot = candidate
            self._reset_endpoint_capability_declarations(
                candidate,
                changed_fields,
            )
            if candidate.is_custom:
                snapshot = self._provider_from_data(
                    candidate.model_dump(),
                )
            if _CONNECTION_CONFIG_FIELDS.intersection(changed_fields):
                self._reset_model_availability(snapshot)
                invalidate_api_metadata(snapshot)
                snapshot.models_syncing = False
            self._save_provider_snapshot(provider_id, snapshot)
            retired = self._install_provider_snapshot(provider_id, snapshot)
            if changed_fields:
                self._bump_provider_revision(provider_id)
            if retired is not None:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    asyncio.run(retired.close())
                else:
                    loop.create_task(retired.close())
            return True

    def _merge_persisted_discovery_state(
        self,
        provider_id: str,
        provider: Provider,
    ) -> None:
        """Keep a completed discovery snapshot during a legacy sync update."""
        if provider_id in self.plugin_providers:
            return
        persisted = self.load_provider(
            provider_id,
            is_builtin=provider_id in self.builtin_providers,
        )
        if persisted is None or persisted.models_last_synced_at is None:
            return
        provider.discovered_models = [
            model.model_copy(deep=True)
            for model in persisted.discovered_models
        ]
        provider.models_last_synced_at = persisted.models_last_synced_at
        provider.models_last_sync_error = persisted.models_last_sync_error

    def _bump_provider_revision(self, provider_id: str) -> int:
        """Invalidate derived cards and reject stale async operations."""
        provider_id = self._normalize_provider_id(provider_id)
        provider = self.get_provider(provider_id)
        if provider is not None:
            # The manager owns revision and derived-pool invalidation.
            # pylint: disable-next=protected-access
            provider._resolved_pool = None
        revision = self._provider_revisions.get(provider_id, 0) + 1
        self._provider_revisions[provider_id] = revision
        return revision

    def _provider_revision(self, provider_id: str) -> int:
        """Return the current runtime revision for a provider."""
        provider_id = self._normalize_provider_id(provider_id)
        return self._provider_revisions.get(provider_id, 0)

    def _is_current_provider(
        self,
        provider_id: str,
        provider: Provider,
        revision: int,
    ) -> bool:
        """Check that an async operation still targets the live provider."""
        provider_id = self._normalize_provider_id(provider_id)
        if revision != self._provider_revision(provider_id):
            return False
        if provider_id in self.plugin_providers:
            return True
        return self.get_provider(provider_id) is provider

    @staticmethod
    def _reset_endpoint_capability_declarations(
        provider: Provider,
        changed_fields: set[str],
    ) -> None:
        """Drop gateway capability declarations when the endpoint changes.

        ``supports_openai_prompt_cache`` describes one specific endpoint
        reached over one request protocol: it says the gateway behind
        ``base_url`` accepts the OpenAI prompt cache parameters on the
        API that ``chat_model`` selects. Carrying the declaration over to
        a different gateway, or to the other protocol of the same one
        (``OpenAIResponseModel`` posts to ``/responses``,
        ``OpenAIChatModel`` to ``/chat/completions``), would apply the
        verified capability where the parameters may be rejected
        upstream, so the declaration is dropped when ``base_url`` or
        ``chat_model`` actually changes and kept for every other update
        (a name, an API key, or resubmitting the current values).
        """
        if not _ENDPOINT_CHANGE_FIELDS.intersection(changed_fields):
            return
        if getattr(provider, "supports_openai_prompt_cache", None):
            provider.supports_openai_prompt_cache = False

    @staticmethod
    def _reset_model_availability(provider: ProviderInfo) -> None:
        """Invalidate probe results after connection settings change."""
        for model in provider.models + provider.extra_models:
            model.availability_status = "unverified"
            model.availability_message = None
            model.availability_http_status = None
            model.availability_retryable = True
            model.availability_checked_at = None
            model.availability_verification = "unverified"
        for model in provider.discovered_models:
            model.availability_status = "unverified"
            model.availability_message = None
            model.availability_http_status = None
            model.availability_retryable = True
            model.availability_checked_at = None
            model.availability_verification = "unverified"

    def _resolve_custom_provider_id(self, provider_id: str) -> str:
        """Resolve provider ID conflicts for a custom provider."""
        base_id = provider_id
        if self._normalize_provider_id(base_id) in self.builtin_providers:
            base_id = f"{base_id}-custom"

        resolved_id = base_id
        while (
            self._normalize_provider_id(resolved_id) in self.builtin_providers
            or self._normalize_provider_id(resolved_id)
            in self.custom_providers
            or self._normalize_provider_id(resolved_id)
            in self.plugin_providers
        ):
            resolved_id = f"{resolved_id}-new"

        return resolved_id

    def _ensure_plugin_provider_id_available(
        self,
        provider_id: str,
    ) -> str:
        """Reject plugin IDs that collide with any registered provider."""
        provider_key = self._normalize_provider_id(provider_id)
        if (
            provider_key in self.builtin_providers
            or provider_key in self.custom_providers
            or provider_key in self.plugin_providers
        ):
            raise ProviderError(
                message=(
                    f"Plugin provider ID '{provider_id}' conflicts with "
                    "an existing provider."
                ),
            )
        return provider_key

    async def add_custom_provider(self, provider_data: ProviderInfo):
        # Add a new custom provider with the given data. This will update the
        # providers.json file and make the new provider available in the UI.
        try:
            requested_id = validate_custom_provider_id(provider_data.id)
        except ValueError as exc:
            raise ProviderError(message=str(exc)) from exc
        if provider_identity_key(requested_id) == PROVIDER_ID:
            raise ProviderError(message="Organization provider is reserved")
        provider_payload = provider_data.model_dump()
        # ``max_input_length`` equal to the historical 128K default is only
        # distinguishable from an omitted value while the request model still
        # carries Pydantic's field-presence information. Preserve that intent
        # before model_dump/storage erase it. This is deliberately scoped to
        # the user-facing custom-provider ingestion path: legacy provider JSON
        # serialized every default field, so applying the same inference while
        # loading from disk would incorrectly mark all old 128K defaults as
        # explicit overrides.
        for field in ("models", "extra_models"):
            source_models = getattr(provider_data, field, ())
            payload_models = provider_payload.get(field, ())
            for source, payload in zip(source_models, payload_models):
                if "max_input_length" in source.model_fields_set:
                    payload["max_input_length_configured"] = True
        provider_payload["id"] = self._resolve_custom_provider_id(
            requested_id,
        )
        provider_payload["is_custom"] = True
        provider = self._provider_from_data(
            provider_payload,
        )  # Validate provider data
        # For custom providers, we assume they don't support connection check
        # without model config, to avoid false negatives in the UI.
        provider.support_connection_check = False
        await self.save_provider_config_async(provider.id, provider)
        provider_key = self._normalize_provider_id(provider.id)
        self.custom_providers[provider_key] = provider
        self._bump_provider_revision(provider.id)
        return await provider.get_info()

    def remove_custom_provider(self, provider_id: str) -> bool:
        # Remove a custom provider by its ID. This will update the
        # providers.json file and remove the provider from the UI.
        provider_id = self._normalize_provider_id(provider_id)
        if provider_id in self.custom_providers:
            self._bump_provider_revision(provider_id)
            del self.custom_providers[provider_id]
            provider_path = self._provider_config_path(provider_id)
            if provider_path.exists():
                os.remove(provider_path)
            return True
        return False

    async def remove_custom_provider_async(self, provider_id: str) -> bool:
        """Remove a custom provider without blocking the event loop."""
        provider_id = self._normalize_provider_id(provider_id)
        lock = self._provider_save_locks.setdefault(
            provider_id,
            asyncio.Lock(),
        )

        async def remove_provider() -> bool:
            async with lock:
                if provider_id not in self.custom_providers:
                    return False
                provider_path = await self._provider_config_path_async(
                    provider_id,
                )
                await run_sync_io(provider_path.unlink, missing_ok=True)
                self._bump_provider_revision(provider_id)
                del self.custom_providers[provider_id]
                await self.clear_invalid_default_models(provider_id, None)
                return True

        return await run_async_to_completion(remove_provider())

    async def activate_model(
        self,
        provider_id: str,
        model_id: str,
        *,
        model_type: ModelType = "chat",
    ):
        """Select a typed global default; only chat triggers media probing."""
        provider_id = self._normalize_provider_id(provider_id)
        provider = await run_sync_io(self.get_provider, provider_id)
        if not provider:
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )
        if not provider.enabled:
            raise ProviderError(message=f"Provider is disabled")
        provider.validate_model_selection(model_id, model_type)
        if model_type == "decision":
            from .typesafe_provider import (
                TypeSafeEvaluationError,
                validate_decision_provider,
            )

            try:
                validate_decision_provider(provider_id, provider)
            except TypeSafeEvaluationError as exc:
                raise ProviderError(message=str(exc)) from exc
        provider_id = provider.id
        active_model = ModelSlotConfig(
            provider_id=provider_id,
            model=model_id,
        )
        await self.save_active_model_async(active_model, model_type=model_type)
        if model_type != "chat":
            return

        # Drop a stale ``rejects_media`` entry for this model so that a
        # transient upstream failure (e.g. a gateway misroute) does not
        # keep stripping images after re-selection.  Other capabilities
        # and other models are left untouched.
        from .model_capability_cache import get_capability_cache

        get_capability_cache().forget(
            f"{provider_id}:{model_id}",
            "rejects_media",
        )

        if provider_id != PROVIDER_ID:
            self.maybe_probe_multimodal(provider_id, model_id)

    def maybe_probe_multimodal(self, provider_id: str, model_id: str) -> None:
        """Schedule multimodal probing for a model if capability is unknown."""
        provider = self.get_provider(provider_id)
        # Auto-probe multimodal if not yet probed
        for model in provider.all_models():
            if (
                model.id == model_id
                and provider.model_capabilities(model).supports_multimodal
                is None
            ):
                asyncio.create_task(
                    self._auto_probe_multimodal(provider_id, model_id),
                )
                break

    async def _auto_probe_multimodal(
        self,
        provider_id: str,
        model_id: str,
    ) -> None:
        """Background probe that doesn't block model activation."""
        try:
            result = await self.probe_model_multimodal(provider_id, model_id)
            logger.info(
                "Auto-probe for %s/%s: image=%s, video=%s",
                sanitize_log_value(provider_id),
                sanitize_log_value(model_id),
                result.get("supports_image"),
                result.get("supports_video"),
            )
            # Heal a poisoned ``rejects_media`` cache entry: if the
            # probe actually saw the image, force ``rejects_media`` to
            # False so subsequent ``_reasoning`` calls stop stripping
            # media.  Without this, a stale entry written from an
            # unrelated 400 (request too large, malformed block fields)
            # would silently drop every future image.
            if result.get("supports_image"):
                from .model_capability_cache import get_capability_cache

                get_capability_cache().learn(
                    f"{provider_id}:{model_id}",
                    "rejects_media",
                    False,
                )
        except Exception as e:
            logger.warning("Auto-probe multimodal failed: %s", e)

    async def add_model_to_provider(
        self,
        provider_id: str,
        model_info: ModelInfo,
    ) -> ProviderInfo:
        provider_id = self._normalize_provider_id(provider_id)
        if not await run_sync_io(self.get_provider, provider_id):
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )
        requested_model = model_info.model_copy(deep=True)

        async def add_model(candidate: Provider) -> bool:
            nonlocal requested_model
            discovered = next(
                (
                    model
                    for model in await run_sync_io(
                        candidate.discovery_candidates,
                    )
                    if model.id.strip() == requested_model.id.strip()
                ),
                None,
            )
            if discovered is not None:
                # Cached failures can outlive permission changes at the
                # provider. Manual additions may need a discovery refresh.
                if discovered.availability_status in {
                    "permission_denied",
                    "model_not_found",
                    "incompatible_api",
                }:
                    reason = (
                        discovered.availability_message
                        or discovered.availability_status
                    )
                    raise ModelAdditionError(
                        message=(
                            f"Model '{requested_model.id}' cannot be added: "
                            f"{reason}"
                        ),
                    )
                payload = discovered.model_dump()
                payload.update(
                    {
                        "id": requested_model.id,
                        "name": requested_model.name or discovered.name,
                        "source": "user",
                    },
                )
                for field in requested_model.model_fields_set:
                    payload[field] = getattr(requested_model, field)
                requested_model = ModelInfo.model_validate(payload)

            added, error_message = await candidate.add_model(requested_model)
            if not added:
                raise ModelAdditionError(
                    message=error_message,
                    details={
                        "provider_id": provider_id,
                        "model_id": requested_model.id,
                    },
                )
            return True

        result = await self._mutate_provider_async(provider_id, add_model)
        if result is None:
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )
        provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )
        return await provider.get_info()

    async def update_model_pool(
        self,
        provider_id: str,
        model_id: str,
        *,
        selected: bool | None = None,
        seen: bool = False,
    ) -> ProviderInfo:
        """Persist explicit selection and read state independently of sync."""

        if hub_mode() and provider_id == PROVIDER_ID:
            return await self._update_hub_selection(
                model_id,
                selected=selected,
                seen=seen,
            )

        async def update(candidate: Provider) -> None:
            model = next(
                (
                    item
                    for item in await run_sync_io(
                        candidate.discovery_candidates,
                    )
                    + candidate.extra_models
                    if item.id == model_id
                ),
                None,
            )
            if model is None:
                raise ProviderError(message=f"Model '{model_id}' not found")
            if selected is True:
                added, error = await candidate.add_model(
                    model.model_copy(deep=True),
                )
                if not added and error:
                    raise ProviderError(message=error)
            elif selected is False:
                active = await run_sync_io(self.get_active_model)
                if (
                    active
                    and active.provider_id == provider_id
                    and (active.model == model_id)
                ):
                    raise ProviderError(
                        message=f"Choose another default model first",
                    )
                for item in candidate.models:
                    if item.id == model_id:
                        item.source = f"builtin"
                if not any(
                    item.id == model_id for item in candidate.discovered_models
                ):
                    copy = model.model_copy(deep=True)
                    copy.source = f"discovered"
                    candidate.discovered_models.append(copy)
                candidate.extra_models = [
                    item
                    for item in candidate.extra_models
                    if item.id != model_id
                ]
                if candidate.is_custom:
                    candidate.models = [
                        item
                        for item in candidate.models
                        if item.id != model_id
                    ]
            if seen and model_id not in candidate.seen_model_ids:
                candidate.seen_model_ids.append(model_id)

        if selected is None:
            lock = self._provider_save_locks.setdefault(
                provider_id,
                asyncio.Lock(),
            )
            async with lock:
                provider = await run_sync_io(self.get_provider, provider_id)
                if provider is None:
                    raise ProviderError(
                        message=f"Provider '{provider_id}' not found",
                    )
                candidate = provider.configuration_snapshot()
                await update(candidate)
                path = await self._provider_config_path_async(provider_id)

                async def save_read_state() -> None:
                    await run_sync_io(
                        self._save_provider_snapshot_locked,
                        provider_id,
                        candidate,
                        path,
                    )
                    # Read receipts do not change the runtime configuration
                    # or invalidate a discovery already in flight.
                    provider.seen_model_ids = list(candidate.seen_model_ids)

                await run_async_to_completion(save_read_state())
        else:
            await self._mutate_provider_async(provider_id, update)
            if selected is False:
                for model_type in self.default_models:
                    await self.clear_active_model_async(
                        provider_id,
                        model_type=model_type,
                        model_id=model_id,
                    )
        provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            raise ProviderError(message=f"Provider '{provider_id}' not found")
        return await provider.get_info(include_candidates=selected is not None)

    async def select_all_models(
        self,
        provider_id: str,
        *,
        selected: bool,
    ) -> ProviderInfo:
        """Change the entire pool in one save, retaining model overrides."""
        if hub_mode() and provider_id == PROVIDER_ID:
            provider = await run_sync_io(self.get_provider, provider_id)
            ids = [model.id for model in provider.models] if selected else []
            state = await run_sync_io(
                hub_model_selection.replace_selection,
                self.root_path / f"hub-model-selection.json",
                ids,
            )
            if not selected:
                await self.clear_active_model_async(provider_id)
            hub_model_selection.apply_selection(
                provider,
                state,
                self.active_model,
            )
            return await provider.get_info()

        async def update(candidate: Provider) -> None:
            configured = candidate.configured_models()
            selected_ids = {model.id for model in configured}
            pool = await run_sync_io(candidate.discovery_candidates)
            if selected:
                for model in pool:
                    if model.id in selected_ids:
                        continue
                    added, error = await candidate.add_model(
                        model.model_copy(deep=True),
                    )
                    if not added and error:
                        raise ProviderError(message=error)
            else:
                retained = {
                    model.id: model for model in candidate.discovered_models
                }
                for model in configured:
                    copy = model.model_copy(deep=True)
                    copy.source = f"discovered"
                    retained[model.id] = copy
                candidate.discovered_models = list(retained.values())
                candidate.extra_models = []
                if candidate.is_custom:
                    candidate.models = []
                else:
                    for model in candidate.models:
                        model.source = f"builtin"

        await self._mutate_provider_async(provider_id, update)
        if not selected:
            for model_type in self.default_models:
                await self.clear_active_model_async(
                    provider_id,
                    model_type=model_type,
                )
        provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            raise ProviderError(message=f"Provider '{provider_id}' not found")
        return await provider.get_info(include_candidates=False)

    async def _update_hub_selection(self, model_id, **changes):
        """Store personal membership without mutating managed providers."""
        provider = await run_sync_io(self.get_provider, PROVIDER_ID)
        if not any(model.id == model_id for model in provider.models):
            raise ProviderError(message=f"Organization model unavailable")
        state = await run_sync_io(
            hub_model_selection.update_selection,
            self.root_path / f"hub-model-selection.json",
            model_id,
            **changes,
        )
        hub_model_selection.apply_selection(provider, state, self.active_model)
        return await provider.get_info()

    async def set_model_hidden(
        self,
        provider_id: str,
        model_id: str,
        *,
        hidden: bool,
    ) -> ProviderInfo:
        """Persist whether one discovery candidate is hidden from the UI."""
        if hub_mode() and provider_id == PROVIDER_ID:
            return await self._update_hub_selection(model_id, hidden=hidden)
        provider_id = self._normalize_provider_id(provider_id)
        if (await run_sync_io(self.get_provider, provider_id)) is None:
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )
        model_id = model_id.strip()
        if not model_id:
            raise ProviderError(message="Model ID cannot be empty.")

        async def set_hidden(candidate: Provider) -> None:
            hidden_ids = set(candidate.hidden_model_ids)
            if hidden:
                hidden_ids.add(model_id)
            else:
                hidden_ids.discard(model_id)
            candidate.hidden_model_ids = sorted(hidden_ids)

        await self._mutate_provider_async(provider_id, set_hidden)
        provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )
        return await provider.get_info()

    async def update_model_config(
        self,
        provider_id: str,
        model_id: str,
        config: Dict,
    ) -> ProviderInfo:
        """Update per-model configuration and persist to disk."""
        provider_id = self._normalize_provider_id(provider_id)
        if (await run_sync_io(self.get_provider, provider_id)) is None:
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )
        config_snapshot = dict(config)

        async def update_model(candidate: Provider) -> None:
            if (
                candidate.get_model_info(model_id) is None
                and candidate.get_discovered_model_info(model_id) is None
            ):
                pool = await run_sync_io(candidate.discovery_candidates)
                card = next((m for m in pool if m.id == model_id), None)
                if card is not None:
                    candidate.discovered_models.append(
                        card.model_copy(deep=True),
                    )
            if not candidate.update_model_config(model_id, config_snapshot):
                raise ModelNotFoundException(
                    model_name=f"{provider_id}/{model_id}",
                    details={
                        "provider_id": provider_id,
                        "model_id": model_id,
                    },
                )

        await self._mutate_provider_async(provider_id, update_model)
        provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )
        return await provider.get_info()

    async def delete_model_from_provider(
        self,
        provider_id: str,
        model_id: str,
    ) -> ProviderInfo:
        provider_id = self._normalize_provider_id(provider_id)
        if (await run_sync_io(self.get_provider, provider_id)) is None:
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )

        async def delete_model(candidate: Provider) -> None:
            deleted, error_message = await candidate.delete_model(
                model_id=model_id,
            )
            if not deleted:
                raise ProviderError(message=error_message)

        await self._mutate_provider_async(provider_id, delete_model)
        provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            raise ProviderError(
                message=f"Provider '{provider_id}' not found.",
            )
        return await provider.get_info()

    async def probe_model_multimodal(
        self,
        provider_id: str,
        model_id: str,
        image_only: bool = False,
    ) -> dict:
        """Probe a model's multimodal capabilities and persist the result.

        Args:
            provider_id: Provider identifier.
            model_id: Model identifier.
            image_only: When True, skip the video probe for a faster result.
                Only ``supports_image`` will be accurate; ``supports_video``
                will remain at its previous value (not updated).
        """
        provider_id = self._normalize_provider_id(provider_id)
        provider = await run_sync_io(self.get_provider, provider_id)
        if provider is None:
            return {"error": f"Provider '{provider_id}' not found"}

        async def probe_model(candidate: Provider) -> Any:
            candidate.validate_chat_model(model_id)
            probe_result = await probe(
                candidate,
                model_id,
                image_only=image_only,
            )
            for model in candidate.all_models():
                if model.id != model_id:
                    continue
                if (
                    probe_result.supports_image is not None
                    and "supports_image" not in model.config_overrides
                ):
                    model.supports_image = probe_result.supports_image
                if (
                    not image_only
                    and probe_result.supports_video is not None
                    and "supports_video" not in model.config_overrides
                ):
                    model.supports_video = probe_result.supports_video
                values = (model.supports_image, model.supports_video)
                model.supports_multimodal = (
                    True
                    if True in values
                    else False
                    if all(v is False for v in values)
                    else None
                )
                model.probe_source = getattr(
                    probe_result,
                    "probe_source",
                    "probed",
                )
                break
            return probe_result

        # Preparing a plugin endpoint can publish its new connection.
        async with provider._multimodal_probe(model_id) as probe:
            result = await self._mutate_provider_async(
                provider_id,
                probe_model,
            )
        if result is None:
            return {"error": f"Provider '{provider_id}' not found"}

        # Compare probe result against expected baseline
        from .capability_baseline import compare_probe_result

        expected = self._capability_registry.get_expected(
            provider_id,
            model_id,
        )
        if expected:
            discrepancies = compare_probe_result(
                expected,
                result.supports_image,
                result.supports_video,
            )
            for d in discrepancies:
                logger.warning(
                    "Probe discrepancy: %s/%s %s expected=%s actual=%s (%s)",
                    d.provider_id,
                    d.model_id,
                    d.field,
                    d.expected,
                    d.actual,
                    d.discrepancy_type,
                )

        return {
            "supports_image": result.supports_image,
            "supports_video": result.supports_video,
            "supports_multimodal": result.supports_multimodal,
            "image_message": result.image_message,
            "video_message": result.video_message,
        }

    def _apply_default_annotations(self, *, refresh: bool = False) -> None:
        """Apply doc-based default annotations for unprobed models."""
        self._annotation_service = ProviderAnnotationService(
            self._capability_registry,
        )
        self._annotation_service.apply(
            self.builtin_providers.values(),
            refresh=refresh,
        )

    def unregister_plugin_provider(self, provider_id: str) -> bool:
        """Remove a plugin provider from memory.

        Removes the provider from ``self.plugin_providers`` so it no
        longer appears in the model list.  The persisted configuration
        file (``plugin_path/{provider_id}.json``) is intentionally
        kept on disk so that user-configured keys survive a
        reinstall.

        Args:
            provider_id: Plugin provider identifier to remove.

        Returns:
            ``True`` if the provider was found and removed,
            ``False`` if it was not registered.
        """
        return self._plugin_registry.unregister(provider_id)

    @staticmethod
    def get_instance() -> "ProviderManager":
        """Get the singleton instance of ProviderManager."""
        if ProviderManager._instance is None:
            ProviderManager._instance = ProviderManager()
        return ProviderManager._instance

    @staticmethod
    def get_active_chat_model() -> ChatModelBase:
        """Get the currently active provider/model configuration."""
        manager = ProviderManager.get_instance()
        model = manager.get_active_model()
        if model is None or model.provider_id == "" or model.model == "":
            raise ProviderError(
                message="No active model configured.",
            )
        provider = manager.get_provider(model.provider_id)
        if provider is None:
            raise ProviderError(
                message=f"Active provider '{model.provider_id}' not found.",
            )
        if not provider.enabled:
            raise ProviderError(message=f"Provider is disabled")
        provider.validate_chat_model(model.model)
        return provider.get_chat_model_instance(model.model)
