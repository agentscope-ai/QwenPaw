# -*- coding: utf-8 -*-
"""API routes for LLM providers and models."""

from __future__ import annotations

import logging
from typing import Dict, List, Literal, Optional
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator

from qwenpaw.exceptions import (
    AppBaseException,
    ModelAdditionError,
)

from ..agent_context import get_agent_for_request
from ..utils import schedule_agent_reload
from ...config.config import (
    AgentProfileConfig,
    load_agent_config,
    save_agent_config,
    update_agent_config_async,
)
from ...hub.model_service.runtime_policy import require_model_route
from ...plugins.activity import PluginBusyError
from ...plugins.errors import SDKError
from ...providers.thinking import ThinkingControl
from ...providers.model_pool import (
    ModelPoolPage,
    ModelPoolQuery,
    model_pool_page,
)
from ...providers.provider import (
    ModelInfo,
    ProviderInfo,
    provider_identity_key,
    validate_custom_provider_id,
)
from ...providers.provider_discovery_policy import (
    CUSTOM_CHAT_MODEL_NAMES,
    CustomChatModelName,
)
from ...providers.realtime_voice import (
    RealtimeVoiceModelConfig,
    RealtimeVoiceVadConfig,
)
from ...config.config import ActiveModelsInfo
from ...providers.provider_manager import ProviderManager
from ...providers.model_metadata import list_model_templates
from ...providers.model_resolution import resolve_model_info
from ...providers.hub_managed import (
    PROVIDER_ID,
    directory,
    hub_mode,
    managed_provider,
    managed_slot,
)
from ...providers.model_selection import resolve_disabled_provider_fallback
from ...utils.io_utils import run_sync_io
from ...utils.logging import sanitize_log_value
from ...providers.openrouter_provider import OpenRouterProvider
from ...config.config import ModelSlotConfig, ModelType

from .model_validation import validate_model_slot as _validate_model_slot

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/models", tags=["models"])

ChatModelName = Literal[
    "OpenAIChatModel",
    "OpenAIResponseModel",
    "AnthropicChatModel",
    "GeminiChatModel",
    "DashScopeChatModel",
]

# effective: agent-specific if set, otherwise global
# global: the global model only, ignoring any agent-specific setting
# agent: a specific agent's model only, error if not set
ActiveModelReadScope = Literal["effective", "global", "agent"]
ActiveModelWriteScope = Literal["global", "agent"]
ModelAvailabilityStatus = Literal[
    "available",
    "permission_denied",
    "model_not_found",
    "incompatible_api",
    "rate_limited",
    "transient_error",
    "unverified",
]
ModelSlotKind = Literal["llm", "realtime_voice", "voice_router"]


@router.get("/hub-status")
async def hub_model_status():
    """Probe the runtime's model-only connection for its provisioner."""
    catalog = await run_sync_io(directory)
    return {"connected": True, "revision": catalog["revision"]}


async def get_provider_manager(request: Request) -> ProviderManager:
    """Get the provider manager from app state.

    Args:
        request: FastAPI request object
    """
    if hub_mode() and request.path_params.get("provider_id") == PROVIDER_ID:
        require_model_route(
            request.url.path.removeprefix(f"/api/"),
            request.method,
        )
    return request.app.state.provider_manager


def _active_models_info(
    manager: ProviderManager,
    active_llm: ModelSlotConfig | None,
    active_realtime_voice: ModelSlotConfig | None = None,
    active_voice_router: ModelSlotConfig | None = None,
    effective_voice_router: ModelSlotConfig | None = None,
    *,
    provider: object | None = None,
) -> ActiveModelsInfo:
    """Build active-model metadata using the runtime context resolver."""
    effective_max_input_length = None
    if active_llm and active_llm.provider_id and active_llm.model:
        resolved_provider = (
            provider
            if provider is not None
            else manager.get_provider(active_llm.provider_id)
        )
        if resolved_provider is not None:
            effective_max_input_length = resolved_provider.get_context_size(
                active_llm.model,
            )
    return ActiveModelsInfo(
        active_llm=active_llm,
        default_models=manager.default_models,
        active_realtime_voice=active_realtime_voice,
        active_voice_router=active_voice_router,
        effective_voice_router=(
            effective_voice_router or active_voice_router or active_llm
        ),
        effective_max_input_length=effective_max_input_length,
    )


def _hub_active_models_info_sync(
    manager: ProviderManager,
    selected: ModelSlotConfig,
) -> ActiveModelsInfo:
    """Validate a Hub-managed slot against the catalog in one sync call."""
    catalog = directory()
    if selected.model not in {model[f"id"] for model in catalog[f"models"]}:
        return _active_models_info(manager, None)
    slot = ModelSlotConfig(provider_id=PROVIDER_ID, model=selected.model)
    provider = managed_provider(catalog)
    return _active_models_info(manager, slot, provider=provider)


async def _hub_active_models_info(
    manager: ProviderManager,
    selected: ModelSlotConfig,
) -> ActiveModelsInfo:
    """Validate a Hub-managed slot against the catalog in a single hop."""
    return await run_sync_io(
        _hub_active_models_info_sync,
        manager,
        selected,
    )


class ProviderConfigRequest(BaseModel):
    enabled: bool | None = None
    api_key: Optional[str] = Field(default=None)
    base_url: Optional[str] = Field(default=None)
    name: Optional[str] = Field(
        default=None,
        description=("New display name. Only applied to custom providers."),
    )
    chat_model: Optional[ChatModelName] = Field(
        default=None,
        description="Chat model class name for protocol selection",
    )
    generate_kwargs: Optional[dict] = Field(
        default=None,
        description=(
            "Configuration in json format, will be expanded "
            "and passed to generation calls "
            "(e.g., openai.chat.completions, anthropic.messages)."
        ),
    )
    custom_headers: Optional[Dict[str, str]] = Field(
        default=None,
        description="Custom HTTP headers to include in every API request.",
    )
    auth_mode: Optional[Literal["api_key", "auth_token"]] = Field(
        default=None,
        description=(
            "Authentication mode: 'api_key' or 'auth_token'. "
            "Only applies to Anthropic-compatible providers."
        ),
    )
    auto_discover: bool = Field(
        default=True,
        description="Discover models after saving a supported provider",
    )


def _should_auto_discover(
    body: ProviderConfigRequest | CreateCustomProviderRequest,
    provider: object | None,
) -> bool:
    """Return whether a saved provider should start discovery."""
    if not body.auto_discover or provider is None:
        return False
    if not getattr(provider, "support_model_discovery", False):
        return False
    api_key = getattr(provider, "api_key", None)
    require_api_key = getattr(
        provider,
        f"discovery_requires_auth",
        getattr(provider, f"require_api_key", True),
    )
    return bool(api_key or not require_api_key)


class ModelSlotRequest(BaseModel):
    provider_id: str | None = Field(..., description="Provider to use")
    model: str | None = Field(..., description="Model identifier")
    model_type: ModelType = "chat"
    scope: ActiveModelWriteScope = Field(
        ...,
        description="Whether to update the global model or a specific agent",
    )
    agent_id: Optional[str] = Field(
        default=None,
        description="Target agent ID when scope is 'agent'",
    )
    slot: ModelSlotKind = Field(
        default="llm",
        description="Model slot to update",
    )
    inherit: bool = Field(
        default=False,
        description="Clear an optional slot and inherit its fallback",
    )


class RealtimeVoiceModelConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    region: str = Field(min_length=1, max_length=64)
    realtime_model: str = Field(min_length=1, max_length=256)
    endpoint: str | None = Field(default=None, max_length=2048)
    voice: str = Field(min_length=1, max_length=128)
    language: str = Field(min_length=1, max_length=64)
    vad: RealtimeVoiceVadConfig
    continuation_grace_ms: int = Field(ge=0, le=5000)
    presentation_capacity: int = Field(default=32, ge=1, le=128)
    playback_timeout_seconds: int = Field(default=90, ge=10, le=300)
    max_history_turns: int = Field(ge=1, le=50)
    max_session_seconds: int = Field(ge=60, le=14400)


class CreateCustomProviderRequest(BaseModel):
    id: str = Field(...)
    name: str = Field(...)
    default_base_url: str = Field(default="")
    api_key: str = Field(default="")
    api_key_prefix: str = Field(default="")
    chat_model: CustomChatModelName = Field(default="OpenAIChatModel")
    models: List[ModelInfo] = Field(default_factory=list)
    auto_discover: bool = True

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        """Reject IDs that are unsafe as cross-platform file names."""
        return validate_custom_provider_id(value)


class AddModelRequest(BaseModel):
    model_type: ModelType = "chat"
    template_id: str | None = None
    max_input_length_auto_detected: int | None = Field(default=None, ge=1)
    id: str = Field(...)
    name: str = Field(...)
    is_free: bool = Field(
        default=False,
        description="Whether this model is free to use",
    )
    supports_multimodal: Optional[bool] = Field(
        default=None,
        description="Whether the model supports multimodal input",
    )
    supports_image: Optional[bool] = Field(
        default=None,
        description="Whether the model supports image input",
    )
    supports_video: Optional[bool] = Field(
        default=None,
        description="Whether the model supports video input",
    )
    probe_source: Optional[str] = Field(
        default=None,
        description="Source of capability metadata",
    )


class ModelConfigRequest(BaseModel):
    model_type: ModelType = "chat"
    thinking_control: ThinkingControl | None = None
    supports_image: bool | None = None
    supports_video: bool | None = None
    supports_audio: bool | None = None
    supports_tool_calling: bool | None = None
    template_id: str | None = None
    confirm_paid: bool = False
    max_input_length: Optional[int] = Field(
        default=None,
        ge=1000,
        description="Maximum input context window size (tokens).",
    )
    generate_kwargs: Optional[dict] = Field(
        default_factory=dict,
        description=(
            "Per-model generation parameters in JSON format. "
            "These override provider-level generate_kwargs."
        ),
    )

    @field_validator("generate_kwargs")
    @classmethod
    def validate_generate_kwargs(cls, value: Optional[dict]) -> Optional[dict]:
        """Validate and normalize typed generation parameters."""
        if value is None:
            return None
        normalized = dict(value)
        max_tokens = normalized.get("max_tokens")
        if max_tokens is None:
            normalized.pop("max_tokens", None)
            return normalized
        if (
            isinstance(max_tokens, bool)
            or not isinstance(max_tokens, int)
            or max_tokens < 1
        ):
            raise ValueError(
                "generate_kwargs.max_tokens must be an integer >= 1",
            )
        return normalized

    relay_reasoning: Optional[bool] = Field(
        default=None,
        description="Whether to relay reasoning_content in subsequent turns.",
    )
    thinking_enabled: Optional[bool] = Field(
        default=None,
        description="Enable/disable thinking for this model.",
    )
    thinking_budget: Optional[int] = Field(
        default=None,
        ge=1,
        description="Token budget for thinking.",
    )
    reasoning_effort: Optional[str] = Field(
        default=None,
        description="Reasoning effort level (low/medium/high).",
    )


async def _load_agent_model_slots(
    request: Request,
    agent_id: str,
) -> tuple[
    ModelSlotConfig | None,
    ModelSlotConfig | None,
    ModelSlotConfig | None,
]:
    """Load Agent model slots from one configuration snapshot."""
    workspace = await get_agent_for_request(request, agent_id=agent_id)
    agent_config = await run_sync_io(
        load_agent_config,
        workspace.agent_id,
    )
    return (
        agent_config.active_model,
        agent_config.active_realtime_model,
        agent_config.active_voice_router_model,
    )


def _validate_realtime_model_slot(
    manager: ProviderManager,
    provider_id: str,
    model_id: str,
) -> None:
    try:
        manager.resolve_realtime_voice_config(
            ModelSlotConfig(provider_id=provider_id, model=model_id),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _setup_provider_info(info: ProviderInfo) -> ProviderInfo:
    """Expose the connection status and stored model lists used for setup."""
    return ProviderInfo(
        id=info.id,
        name=info.name,
        base_url=info.base_url,
        api_key=info.masked_api_key(),
        api_key_prefix=info.api_key_prefix,
        api_key_prefixes=info.api_key_prefixes,
        freeze_url=info.freeze_url,
        require_api_key=info.require_api_key,
        is_custom=info.is_custom,
        is_local=info.is_local,
        enabled=info.enabled,
        chat_model=info.chat_model,
        models=info.models,
        extra_models=info.extra_models,
        removed_model_ids=info.removed_model_ids,
    )


@router.get(
    "",
    response_model=List[ProviderInfo],
    summary="List all providers",
)
async def list_all_providers(
    manager: ProviderManager = Depends(get_provider_manager),
    view: Literal["selected", "stored", "unavailable"] = "selected",
) -> List[ProviderInfo]:
    if view == "selected":
        return await manager.list_provider_info()
    if view == "unavailable":
        saved = await run_sync_io(manager.saved_plugin_provider_infos)
        return [_setup_provider_info(info) for info in saved.values()]
    providers = await manager.list_provider_info(
        include_unselected_models=True,
    )
    return [_setup_provider_info(info) for info in providers]


@router.get(
    f"/{{provider_id}}/pool",
    response_model=ModelPoolPage,
    response_model_exclude_none=True,
)
async def provider_model_pool(
    provider_id: str,
    query: ModelPoolQuery = Depends(),
    manager: ProviderManager = Depends(get_provider_manager),
) -> ModelPoolPage:
    """Load only the requested page without blocking the event loop."""
    provider = await run_sync_io(manager.get_provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail=f"Provider not found")
    return await run_sync_io(model_pool_page, provider, query)


@router.get(f"/model-templates")
async def model_templates() -> list[dict[str, str]]:
    """List exact model templates available for deployment aliases."""
    return await run_sync_io(list_model_templates)


@router.get(f"/{{provider_id}}/model-info", response_model=ModelInfo)
async def preview_model_info(
    provider_id: str,
    model_id: str,
    template_id: str | None = None,
    manager: ProviderManager = Depends(get_provider_manager),
) -> ModelInfo:
    """Resolve model metadata locally before adding a deployment."""
    provider = await run_sync_io(manager.get_provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail=f"Provider not found")
    model = provider.get_model_info(model_id) or ModelInfo(
        id=model_id,
        name=model_id,
    )
    model = model.model_copy(update={f"template_id": template_id})
    return await run_sync_io(
        resolve_model_info,
        provider,
        model,
        provider.get_discovered_model_info(model_id),
    )


@router.get(
    "/{provider_id}/config",
    response_model=ProviderInfo,
    response_model_include={
        "id",
        "name",
        "base_url",
        "api_key",
        "api_key_prefix",
        "api_key_prefixes",
        "freeze_url",
        "require_api_key",
        "is_custom",
    },
)
async def get_provider_config(
    provider_id: str,
    manager: ProviderManager = Depends(get_provider_manager),
):
    """Read the editable connection settings, including for an offline plugin."""
    provider = await run_sync_io(manager.get_provider, provider_id)
    if provider is None:
        saved = await run_sync_io(manager.saved_plugin_provider_infos)
        provider = saved.get(provider_identity_key(provider_id))
    if provider is None:
        raise HTTPException(404, f"Provider '{provider_id}' not found")
    return provider.model_copy(update={"api_key": provider.masked_api_key()})


@router.put(
    "/{provider_id}/config",
    response_model=ProviderInfo,
    summary="Configure a provider",
)
async def configure_provider(
    background_tasks: BackgroundTasks,
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    body: ProviderConfigRequest = Body(...),
) -> ProviderInfo:
    provider = await run_sync_io(manager.get_provider, provider_id)
    if (
        provider is not None
        and provider.is_custom
        and body.chat_model is not None
        and body.chat_model not in CUSTOM_CHAT_MODEL_NAMES
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported custom protocol: {body.chat_model}",
        )
    config = {
        f"enabled": body.enabled,
        "api_key": body.api_key,
        "base_url": body.base_url,
        "chat_model": body.chat_model,
        "generate_kwargs": body.generate_kwargs,
        "custom_headers": body.custom_headers,
        "auth_mode": body.auth_mode,
    }
    # Renaming is restricted to custom providers so built-in
    # provider names stay immutable.
    name = body.name.strip() if body.name else None
    if name and provider is not None and provider.is_custom:
        config["name"] = name
    if provider is None:
        saved = await manager.update_saved_plugin_provider_async(
            provider_id,
            config,
        )
        if saved is not None:
            return saved.model_copy(update={"api_key": saved.masked_api_key()})
    if not await manager.update_provider_async(provider_id, config):
        raise HTTPException(
            status_code=404,
            detail=f"Provider '{provider_id}' not found",
        )

    provider = await run_sync_io(manager.get_provider, provider_id)
    if _should_auto_discover(body, provider):
        prepared_discovery = await manager.prepare_provider_model_discovery(
            provider_id,
        )
        if prepared_discovery is not None:
            background_tasks.add_task(
                manager.discover_provider_models,
                provider_id,
                prepared_discovery=prepared_discovery,
            )

    provider_info = await manager.get_provider_info(provider_id)
    if provider_info is None:
        raise HTTPException(
            status_code=404,
            detail=f"Provider '{provider_id}' not found after update",
        )
    return provider_info


@router.post(
    "/custom-providers",
    response_model=ProviderInfo,
    summary="Create a custom provider",
    status_code=201,
)
async def create_custom_provider_endpoint(
    background_tasks: BackgroundTasks,
    manager: ProviderManager = Depends(get_provider_manager),
    body: CreateCustomProviderRequest = Body(...),
) -> ProviderInfo:
    try:
        provider_info = await manager.add_custom_provider(
            ProviderInfo(
                id=body.id,
                name=body.name,
                base_url=body.default_base_url,
                api_key=body.api_key,
                api_key_prefix=body.api_key_prefix,
                chat_model=body.chat_model,
                extra_models=body.models,
            ),
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    provider = await run_sync_io(manager.get_provider, body.id)
    if _should_auto_discover(body, provider):
        prepared = await manager.prepare_provider_model_discovery(body.id)
        if prepared is not None:
            background_tasks.add_task(
                manager.discover_provider_models,
                body.id,
                prepared_discovery=prepared,
            )
            provider_info = await manager.get_provider_info(body.id)
    return provider_info


class TestConnectionResponse(BaseModel):
    success: bool = Field(..., description="Whether the test passed")
    message: str = Field(..., description="Human-readable result message")
    status: Optional[ModelAvailabilityStatus] = Field(
        default=None,
        description="Structured model availability status",
    )
    http_status: Optional[int] = Field(default=None)
    retryable: Optional[bool] = Field(default=None)
    checked_at: Optional[str] = Field(default=None)
    verification: Optional[
        Literal["live", "provider_only", "catalog", "unverified"]
    ] = Field(default=None)


class TestProviderRequest(BaseModel):
    api_key: Optional[str] = Field(
        default=None,
        description="Optional API key to test",
    )
    base_url: Optional[str] = Field(
        default=None,
        description="Optional Base URL to test",
    )
    chat_model: Optional[ChatModelName] = Field(
        default=None,
        description="Optional chat model class to test protocol behavior",
    )
    custom_headers: Optional[Dict[str, str]] = Field(
        default=None,
        description="Custom headers to use for this test request",
    )
    auth_mode: Optional[Literal["api_key", "auth_token"]] = Field(
        default=None,
        description="Authentication mode to use for this test request",
    )


class TestModelRequest(BaseModel):
    model_id: str = Field(..., description="Model ID to test")


class ModelVisibilityRequest(BaseModel):
    hidden: bool = Field(..., description="Whether to hide the model")


class DiscoverModelsRequest(BaseModel):
    api_key: Optional[str] = Field(
        default=None,
        description="Optional API key to use for discovery",
    )
    base_url: Optional[str] = Field(
        default=None,
        description="Optional Base URL to use for discovery",
    )
    chat_model: Optional[ChatModelName] = Field(
        default=None,
        description="Optional chat model class to use for discovery",
    )


class DiscoverModelsResponse(BaseModel):
    success: bool = Field(..., description="Whether discovery succeeded")
    models: List[ModelInfo] = Field(
        default_factory=list,
        description="Discovered models",
    )
    message: str = Field(
        default="",
        description="Human-readable result message",
    )
    discovered_count: int = Field(
        default=0,
        description=(
            "How many new model candidates were discovered in the catalog"
        ),
    )
    last_synced_at: Optional[str] = Field(default=None)
    used_static_fallback: bool = Field(default=False)
    error_kind: Optional[str] = Field(default=None)


@router.post(
    "/{provider_id}/test",
    response_model=TestConnectionResponse,
    summary="Test provider connection",
)
async def test_provider(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    body: Optional[TestProviderRequest] = Body(default=None),
) -> TestConnectionResponse:
    """Test if a provider's URL and API key are valid."""
    try:
        provider = await run_sync_io(manager.get_provider, provider_id)
        if provider is None:
            raise ValueError(f"Provider '{provider_id}' not found")
        # Build a lightweight Pydantic copy with only the overridden fields;
        # avoids deepcopy which fails when _strip_http_client is cached.
        overrides: dict = {}
        if body and body.api_key:
            overrides["api_key"] = body.api_key
        if body and body.base_url:
            overrides["base_url"] = body.base_url
        if body and body.chat_model:
            overrides["chat_model"] = body.chat_model
        if body and body.custom_headers is not None:
            overrides["custom_headers"] = body.custom_headers
        if body and body.auth_mode in ("api_key", "auth_token"):
            overrides["auth_mode"] = body.auth_mode
        tmp_provider = provider.model_copy(update=overrides)
        ok, msg = await tmp_provider.check_connection()
        return TestConnectionResponse(
            success=ok,
            message=(
                "Connection successful" if ok else f"Connection failed: {msg}"
            ),
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/{provider_id}/discover",
    response_model=DiscoverModelsResponse,
    summary="Discover available models from provider",
)
async def discover_models(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    body: Optional[DiscoverModelsRequest] = Body(default=None),
    save: bool = Query(
        default=True,
        description="Save discovered models to provider",
    ),
) -> DiscoverModelsResponse:
    try:
        provider = await run_sync_io(manager.get_provider, provider_id)
        if provider is None:
            raise HTTPException(
                status_code=404,
                detail=f"Provider '{provider_id}' not found",
            )

        overrides = {
            "api_key": body.api_key if body else None,
            "base_url": body.base_url if body else None,
            "chat_model": body.chat_model if body else None,
        }
        overrides = {
            key: value for key, value in overrides.items() if value is not None
        }
        if save and overrides:
            ok = await manager.update_provider_async(provider_id, overrides)
            if not ok:
                raise HTTPException(
                    status_code=404,
                    detail=f"Provider '{provider_id}' not found",
                )
        provider_override = await run_sync_io(
            manager.materialize_discovery_provider,
            provider_id,
            overrides,
        )
        result = await manager.discover_provider_models(
            provider_id,
            save=save,
            provider_override=provider_override,
        )

        return DiscoverModelsResponse(
            success=result.success,
            models=result.models,
            discovered_count=result.discovered_count,
            last_synced_at=result.last_synced_at,
            used_static_fallback=result.used_static_fallback,
            message=result.error or "",
            error_kind=result.error_kind,
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/{provider_id}/models/test",
    response_model=TestConnectionResponse,
    summary="Test a specific model",
)
async def test_model(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    body: TestModelRequest = Body(...),
) -> TestConnectionResponse:
    """Test if a specific model works with the configured provider."""
    try:
        result = await manager.check_provider_model(
            provider_id,
            body.model_id,
        )
        return TestConnectionResponse(
            success=result.success,
            message=(
                "Model connection successful"
                if result.success
                else f"Model connection failed: {result.message}"
            ),
            status=result.status,
            http_status=result.http_status,
            retryable=result.retryable,
            checked_at=result.checked_at,
            verification=result.verification,
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete(
    "/custom-providers/{provider_id}",
    response_model=List[ProviderInfo],
    summary="Delete a custom provider",
)
async def delete_custom_provider_endpoint(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
) -> List[ProviderInfo]:
    try:
        ok = await manager.remove_custom_provider_async(provider_id)
        if not ok:
            raise ValueError(f"Custom Provider '{provider_id}' not found")
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await manager.list_provider_info()


@router.post(
    "/{provider_id}/models",
    response_model=ProviderInfo,
    summary="Add a model to a provider",
    status_code=201,
)
async def add_model_endpoint(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    body: AddModelRequest = Body(...),
) -> ProviderInfo:
    try:
        model_payload = body.model_dump(exclude_unset=True)
        if "model_type" in body.model_fields_set:
            model_payload["config_overrides"] = ["model_type"]
        provider = await manager.add_model_to_provider(
            provider_id=provider_id,
            model_info=ModelInfo(**model_payload),
        )  # Validate provider exists and add model
    except ModelAdditionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return provider


class ModelPoolRequest(BaseModel):
    selected: bool | None = None
    seen: bool = False


class ModelPoolSelectionRequest(BaseModel):
    selected: bool


@router.put(
    f"/{{provider_id}}/pool/selection",
    response_model=ProviderInfo,
    summary=f"Enable or disable the entire model pool",
)
async def select_all_provider_models(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    body: ModelPoolSelectionRequest = Body(...),
) -> ProviderInfo:
    try:
        return await manager.select_all_models(
            provider_id,
            selected=body.selected,
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put(
    "/{provider_id}/models/{model_id:path}/pool",
    response_model=ProviderInfo,
    summary=f"Select a candidate or mark it as read",
)
async def update_model_pool(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    model_id: str = Path(...),
    body: ModelPoolRequest = Body(...),
) -> ProviderInfo:
    try:
        return await manager.update_model_pool(
            provider_id,
            model_id,
            selected=body.selected,
            seen=body.seen,
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put(
    "/{provider_id}/models/{model_id:path}/visibility",
    response_model=ProviderInfo,
    summary="Hide or restore a discovered model",
)
async def set_model_visibility(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    model_id: str = Path(...),
    body: ModelVisibilityRequest = Body(...),
) -> ProviderInfo:
    try:
        return await manager.set_model_hidden(
            provider_id,
            model_id,
            hidden=body.hidden,
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class ProbeMultimodalResponse(BaseModel):
    supports_image: bool | None = Field(
        default=None,
        description="Whether the model supports image input",
    )
    supports_video: bool | None = Field(
        default=None,
        description="Whether the model supports video input",
    )
    supports_multimodal: bool | None = Field(
        default=None,
        description="Whether the model supports any multimodal input",
    )
    image_message: str = Field(
        default="",
        description="Probe result message for image support",
    )
    video_message: str = Field(
        default="",
        description="Probe result message for video support",
    )


@router.post(
    "/{provider_id}/models/{model_id:path}/probe-multimodal",
    response_model=ProbeMultimodalResponse,
    summary="Probe model multimodal capability",
)
async def probe_model_multimodal(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    model_id: str = Path(...),
) -> ProbeMultimodalResponse:
    """Probe image and video support by sending lightweight test requests."""
    try:
        result = await manager.probe_model_multimodal(provider_id, model_id)
    except PluginBusyError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except SDKError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return ProbeMultimodalResponse(**result)


@router.delete(
    "/{provider_id}/models/{model_id:path}",
    response_model=ProviderInfo,
    summary="Remove a model from a provider",
)
async def remove_model_endpoint(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    model_id: str = Path(...),
) -> ProviderInfo:
    try:
        provider = await manager.delete_model_from_provider(
            provider_id=provider_id,
            model_id=model_id,
        )  # Validate provider and model exist and delete
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return provider


@router.put(
    "/{provider_id}/models/{model_id:path}/config",
    response_model=ProviderInfo,
    summary="Configure per-model generation parameters",
)
async def configure_model(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    model_id: str = Path(...),
    body: ModelConfigRequest = Body(...),
) -> ProviderInfo:
    """Update per-model generate_kwargs that override provider-level
    settings."""
    try:
        config = {
            field: getattr(body, field) for field in body.model_fields_set
        }
        provider_info = await manager.update_model_config(
            provider_id=provider_id,
            model_id=model_id,
            config=config,
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return provider_info


async def _slot_active_models_info(
    manager: ProviderManager,
    slot: ModelSlotConfig | None,
    *,
    is_hub: bool,
) -> ActiveModelsInfo:
    """Resolve active-model info for either a Hub-managed or personal slot."""
    if is_hub and slot is not None and slot.provider_id == PROVIDER_ID:
        return await _hub_active_models_info(manager, slot)
    return await run_sync_io(_active_models_info, manager, slot)


async def _effective_agent_models_info(
    manager: ProviderManager,
    agent_id: str,
    agent_model: ModelSlotConfig,
    *,
    is_hub: bool,
) -> ActiveModelsInfo:
    """Resolve an agent's effective model, falling back when disabled."""
    if is_hub and agent_model.provider_id == PROVIDER_ID:
        return await _hub_active_models_info(manager, agent_model)

    def _resolve_slot():
        provider = manager.get_provider(agent_model.provider_id)
        if provider is not None and not provider.enabled:
            fallback_slot, _ = resolve_disabled_provider_fallback(
                manager,
                is_hub=is_hub,
                hub_provider_id=PROVIDER_ID,
            )
            return fallback_slot, True
        return agent_model, False

    effective_slot, fell_back = await run_sync_io(_resolve_slot)
    if not fell_back:
        logger.info(
            f"Returning agent-specific model for %s: %s",
            sanitize_log_value(agent_id),
            agent_model,
        )
    return await _slot_active_models_info(
        manager,
        effective_slot,
        is_hub=is_hub,
    )


async def _resolve_global_model_slot(
    manager: ProviderManager,
    *,
    is_hub: bool,
) -> ModelSlotConfig | None:
    """Resolve the global default chat slot without extra Hub catalog calls."""
    if (
        is_hub
        and manager.active_model is not None
        and manager.active_model.provider_id == PROVIDER_ID
    ):
        return manager.active_model
    return await run_sync_io(manager.get_active_model)


async def _resolve_effective_agent_model(
    request: Request,
    agent_id: Optional[str],
    *,
    is_hub: bool,
) -> tuple[str | None, ModelSlotConfig | None]:
    """Load the target agent ID and configured model for effective scope.

    In Hub mode agent lookup errors (e.g. 404/403) propagate instead of
    silently falling back to the global default model.
    """
    target_agent_id = agent_id
    if is_hub:
        if target_agent_id is None:
            workspace = await get_agent_for_request(request)
            target_agent_id = workspace.agent_id
        return target_agent_id, await _load_agent_model(
            request,
            target_agent_id,
        )

    try:
        if target_agent_id is None:
            workspace = await get_agent_for_request(request)
            target_agent_id = workspace.agent_id
        return target_agent_id, await _load_agent_model(
            request,
            target_agent_id,
        )
    except (
        HTTPException,
        OSError,
        ValueError,
        TypeError,
        AppBaseException,
    ) as exc:
        logger.warning(
            f"Failed to get agent-specific model: %s",
            exc,
            exc_info=True,
        )
        return target_agent_id, None


@router.put(
    "/{provider_id}/realtime-models/{model_id:path}/config",
    response_model=RealtimeVoiceModelConfig,
    summary="Configure one realtime voice model",
)
async def configure_realtime_voice_model(
    manager: ProviderManager = Depends(get_provider_manager),
    provider_id: str = Path(...),
    model_id: str = Path(...),
    body: RealtimeVoiceModelConfigRequest = Body(...),
) -> RealtimeVoiceModelConfig:
    try:
        return manager.update_realtime_voice_model(
            provider_id,
            model_id,
            body.model_dump(),
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get(
    f"/active",
    response_model=ActiveModelsInfo,
    summary="Get effective active model slots",
)
async def get_active_models(
    request: Request,
    manager: ProviderManager = Depends(get_provider_manager),
    scope: ActiveModelReadScope = Query(default="effective"),
    agent_id: Optional[str] = Query(default=None),
) -> ActiveModelsInfo:
    """Get LLM and realtime voice slots with the same scope semantics.

    - effective: agent-specific first, otherwise global fallback
    - global: ProviderManager global model only
    - agent: a specific agent's configured model only
    """
    is_hub = hub_mode()
    if scope == f"global":
        global_slot = await _resolve_global_model_slot(manager, is_hub=is_hub)
        return await _slot_active_models_info(
            manager,
            global_slot,
            is_hub=is_hub,
        )

    if scope == f"agent":
        if not agent_id:
            raise HTTPException(
                status_code=400,
                detail=f"agent_id is required when scope is 'agent'",
            )
        (
            agent_llm,
            agent_realtime,
            agent_router,
        ) = await _load_agent_model_slots(
            request,
            agent_id,
        )
        return _active_models_info(
            manager,
            agent_llm,
            agent_realtime,
            agent_router,
            agent_router
            or manager.get_active_voice_router_model()
            or agent_llm
            or manager.get_active_model(),
        )

    target_agent_id, agent_model = await _resolve_effective_agent_model(
        request,
        agent_id,
        is_hub=is_hub,
    )
    if agent_model and target_agent_id is not None:
        return await _effective_agent_models_info(
            manager,
            target_agent_id,
            agent_model,
            is_hub=is_hub,
        )
        agent_llm = None
        agent_realtime = None
        agent_router = None

    global_model = await _resolve_global_model_slot(manager, is_hub=is_hub)
    logger.info(f"Returning global model: %s", global_model)
    return await _slot_active_models_info(
        manager,
        global_model,
        is_hub=is_hub,
    )


@router.put(
    "/active",
    response_model=ActiveModelsInfo,
    summary="Set or clear a model selection",
)
async def set_active_model(
    request: Request,
    manager: ProviderManager = Depends(get_provider_manager),
    body: ModelSlotRequest = Body(...),
) -> ActiveModelsInfo:
    """Set typed global defaults or an agent's chat model."""
    if (body.provider_id is None) != (body.model is None):
        raise HTTPException(
            status_code=400,
            detail="provider_id and model must be set or cleared together",
        )
    slot = (
        ModelSlotConfig(provider_id=body.provider_id, model=body.model)
        if body.provider_id is not None
        else None
    )
    if slot and hub_mode() and slot.provider_id == PROVIDER_ID:
        await run_sync_io(
            managed_slot,
            slot,
            explicit=True,
        )
    if slot is None and (
        body.slot == "realtime_voice"
        or (body.slot == "voice_router" and not body.inherit)
    ):
        raise HTTPException(
            status_code=400,
            detail="provider_id and model are required for this voice slot",
        )
    if body.slot == "voice_router":
        if not body.inherit:
            _validate_model_slot(manager, body.provider_id, body.model)
        if body.scope == "global":
            if body.inherit:
                manager.clear_active_voice_router_model()
            else:
                manager.activate_voice_router_model(
                    body.provider_id,
                    body.model,
                )
            return _active_models_info(
                manager,
                manager.get_active_model(),
                manager.get_active_realtime_model(),
                manager.get_active_voice_router_model(),
            )
        if not body.agent_id:
            raise HTTPException(
                status_code=400,
                detail="agent_id is required when scope is 'agent'",
            )
        try:
            workspace = await get_agent_for_request(
                request,
                agent_id=body.agent_id,
            )
            agent_config = load_agent_config(workspace.agent_id)
            agent_config.active_voice_router_model = (
                None if body.inherit else slot
            )
            save_agent_config(workspace.agent_id, agent_config)
            workspace.config.active_voice_router_model = (
                agent_config.active_voice_router_model
            )
            schedule_agent_reload(request, workspace.agent_id)
        except (OSError, ValueError, TypeError, AppBaseException) as exc:
            logger.warning(
                "Failed to save active voice router model: %s",
                exc,
                exc_info=True,
            )
            raise HTTPException(
                status_code=500,
                detail="Failed to save active voice router model",
            ) from exc
        effective_llm = agent_config.active_model or manager.get_active_model()
        return _active_models_info(
            manager,
            effective_llm,
            agent_config.active_realtime_model
            or manager.get_active_realtime_model(),
            agent_config.active_voice_router_model
            or manager.get_active_voice_router_model(),
        )

    if body.slot == "realtime_voice":
        _validate_realtime_model_slot(manager, body.provider_id, body.model)
        if body.scope == "global":
            manager.activate_realtime_model(body.provider_id, body.model)
            return _active_models_info(
                manager,
                manager.get_active_model(),
                manager.get_active_realtime_model(),
                manager.get_active_voice_router_model(),
            )
        if not body.agent_id:
            raise HTTPException(
                status_code=400,
                detail="agent_id is required when scope is 'agent'",
            )
        try:
            workspace = await get_agent_for_request(
                request,
                agent_id=body.agent_id,
            )
            agent_config = load_agent_config(workspace.agent_id)
            agent_config.active_realtime_model = slot
            save_agent_config(workspace.agent_id, agent_config)
            workspace.config.active_realtime_model = slot
            schedule_agent_reload(request, workspace.agent_id)
            agent_llm = agent_config.active_model
            agent_router = agent_config.active_voice_router_model
        except (OSError, ValueError, TypeError, AppBaseException) as exc:
            logger.warning(
                "Failed to save active realtime model: %s",
                exc,
                exc_info=True,
            )
            raise HTTPException(
                status_code=500,
                detail="Failed to save active realtime model",
            ) from exc
        return _active_models_info(
            manager,
            agent_llm or manager.get_active_model(),
            slot,
            agent_router or manager.get_active_voice_router_model(),
        )

    if body.scope == "global":
        try:
            await manager.set_default_model(body.model_type, slot)
        except (
            FileNotFoundError,
            RuntimeError,
            ValueError,
            AppBaseException,
        ) as exc:
            message = str(exc)
            lower_msg = message.lower()
            if "provider" in lower_msg and "not found" in lower_msg:
                raise HTTPException(status_code=404, detail=message) from exc
            raise HTTPException(status_code=400, detail=message) from exc

        return await run_sync_io(
            _active_models_info,
            manager,
            manager.get_active_model(),
            manager.get_active_realtime_model(),
            manager.get_active_voice_router_model(),
        )

    if not body.agent_id:
        raise HTTPException(
            status_code=400,
            detail="agent_id is required when scope is 'agent'",
        )
    if body.model_type != "chat" or slot is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "Use agent model settings to clear or select decision models"
            ),
        )

    await run_sync_io(
        _validate_model_slot,
        manager,
        slot.provider_id,
        slot.model,
    )

    try:
        workspace = await get_agent_for_request(
            request,
            agent_id=body.agent_id,
        )

        def apply_active_model(agent_config: AgentProfileConfig) -> None:
            agent_config.active_model = slot

        agent_config = await update_agent_config_async(
            workspace.agent_id,
            apply_active_model,
        )
        # Hot reload agent (async, non-blocking)
        schedule_agent_reload(request, workspace.agent_id)

    except (
        HTTPException,
        OSError,
        ValueError,
        TypeError,
        AppBaseException,
    ) as exc:
        logger.warning(
            "Failed to save active model to agent config: %s",
            exc,
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to save active model to agent config",
        ) from exc

    if slot.provider_id != PROVIDER_ID:
        manager.maybe_probe_multimodal(slot.provider_id, slot.model)

    return await run_sync_io(
        _active_models_info,
        manager,
        slot,
        agent_config.active_realtime_model
        or manager.get_active_realtime_model(),
        agent_config.active_voice_router_model,
        agent_config.active_voice_router_model
        or manager.get_active_voice_router_model()
        or slot,
    )


# =============================================================================
# OpenRouter-specific endpoints for model discovery with filtering
# =============================================================================


class FilterModelsRequest(BaseModel):
    """Request model for filtering OpenRouter models."""

    providers: List[str] = Field(
        default_factory=list,
        description="Filter by provider/series (e.g., ['openai', 'google'])",
    )
    input_modalities: List[str] = Field(
        default_factory=list,
        description="Required input modalities (e.g., ['image'])",
    )
    output_modalities: List[str] = Field(
        default_factory=list,
        description="Required output modalities (e.g., ['text'])",
    )
    max_prompt_price: Optional[float] = Field(
        default=None,
        description="Maximum prompt price per 1M tokens (e.g., 0.000001)",
    )
    is_free: Optional[bool] = Field(
        default=None,
        description="Whether to return only free models",
    )


class SeriesResponse(BaseModel):
    """Response model for available series/providers."""

    series: List[str] = Field(
        default_factory=list,
        description="Provider series (e.g., ['openai', 'google'])",
    )


class DiscoverExtendedResponse(BaseModel):
    """Response model for extended model discovery."""

    success: bool = Field(..., description="Whether discovery succeeded")
    models: List[dict] = Field(
        default_factory=list,
        description="Discovered models with extended metadata",
    )
    providers: List[str] = Field(
        default_factory=list,
        description="Available provider series",
    )
    total_count: int = Field(
        default=0,
        description="Total number of models discovered",
    )


class FilterModelsResponse(BaseModel):
    """Response model for filtered models."""

    success: bool = Field(..., description="Whether filtering succeeded")
    models: List[dict] = Field(
        default_factory=list,
        description="Filtered models with extended metadata",
    )
    total_count: int = Field(
        default=0,
        description="Total number of models matching filters",
    )


@router.get(
    "/openrouter/series",
    response_model=SeriesResponse,
    summary="Get available OpenRouter provider series",
)
async def get_openrouter_series(
    manager: ProviderManager = Depends(get_provider_manager),
) -> SeriesResponse:
    """Get list of available provider/series from OpenRouter."""
    provider = manager.get_provider("openrouter")
    if provider is None:
        raise HTTPException(
            status_code=404,
            detail="OpenRouter provider not found",
        )

    if not isinstance(provider, OpenRouterProvider):
        raise HTTPException(
            status_code=400,
            detail="Provider is not an OpenRouter provider",
        )

    try:
        series = await provider.get_available_providers()
        return SeriesResponse(series=series)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to fetch series: {str(exc)}",
        ) from exc


@router.post(
    "/openrouter/discover-extended",
    response_model=DiscoverExtendedResponse,
    summary="Discover OpenRouter models with extended metadata",
)
async def discover_openrouter_extended(
    manager: ProviderManager = Depends(get_provider_manager),
    body: Optional[DiscoverModelsRequest] = Body(default=None),
) -> DiscoverExtendedResponse:
    """Discover available models from OpenRouter with full metadata."""
    provider = manager.get_provider("openrouter")
    if provider is None:
        raise HTTPException(
            status_code=404,
            detail="OpenRouter provider not found",
        )

    if not isinstance(provider, OpenRouterProvider):
        raise HTTPException(
            status_code=400,
            detail="Provider is not an OpenRouter provider",
        )

    if body and body.api_key:
        await manager.update_provider_async(
            "openrouter",
            {"api_key": body.api_key},
        )

    try:
        models = await provider.fetch_extended_models()
        providers = await provider.get_available_providers()

        models_dict = [
            {
                "id": m.id,
                "name": m.name,
                "supports_multimodal": m.supports_multimodal,
                "supports_image": m.supports_image,
                "supports_video": m.supports_video,
                "probe_source": m.probe_source,
                "is_free": m.is_free,
                "provider": m.provider,
                "input_modalities": m.input_modalities,
                "output_modalities": m.output_modalities,
                "pricing": m.pricing,
            }
            for m in models
        ]

        return DiscoverExtendedResponse(
            success=True,
            models=models_dict,
            providers=providers,
            total_count=len(models_dict),
        )
    except Exception:
        return DiscoverExtendedResponse(
            success=False,
            models=[],
            providers=[],
            total_count=0,
        )


@router.post(
    "/openrouter/models/filter",
    response_model=FilterModelsResponse,
    summary="Filter OpenRouter models by criteria",
)
async def filter_openrouter_models(
    manager: ProviderManager = Depends(get_provider_manager),
    body: FilterModelsRequest = Body(...),
) -> FilterModelsResponse:
    """Filter OpenRouter models by provider, modalities, and price."""
    provider = manager.get_provider("openrouter")
    if provider is None:
        raise HTTPException(
            status_code=404,
            detail="OpenRouter provider not found",
        )

    if not isinstance(provider, OpenRouterProvider):
        raise HTTPException(
            status_code=400,
            detail="Provider is not an OpenRouter provider",
        )

    try:
        models = await provider.fetch_extended_models()

        filtered_models = provider.filter_models(
            models=models,
            providers=body.providers if body.providers else None,
            input_modalities=(
                body.input_modalities if body.input_modalities else None
            ),
            output_modalities=(
                body.output_modalities if body.output_modalities else None
            ),
            max_prompt_price=body.max_prompt_price,
            is_free=body.is_free,
        )

        models_dict = [
            {
                "id": m.id,
                "name": m.name,
                "supports_multimodal": m.supports_multimodal,
                "supports_image": m.supports_image,
                "supports_video": m.supports_video,
                "probe_source": m.probe_source,
                "is_free": m.is_free,
                "provider": m.provider,
                "input_modalities": m.input_modalities,
                "output_modalities": m.output_modalities,
                "pricing": m.pricing,
            }
            for m in filtered_models
        ]

        return FilterModelsResponse(
            success=True,
            models=models_dict,
            total_count=len(models_dict),
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to filter models: {str(exc)}",
        ) from exc
