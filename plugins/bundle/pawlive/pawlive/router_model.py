# -*- coding: utf-8 -*-
"""Reuse the host's configured model catalog and chat-model factory."""

import logging
from contextlib import asynccontextmanager
from functools import partial
from typing import Literal

from agentscope.message import Base64Source, DataBlock
from pydantic import Field

from qwenpaw.agents.model_factory import create_model_and_formatter_async
from qwenpaw.config.config import ModelSlotConfig, load_agent_config_async
from qwenpaw.plugins.custody import close_connection
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.providers.retry_chat_model import RetryChatModel
from qwenpaw.providers.typesafe_provider import (
    TypeSafeEvaluationError,
    resolve_decision_model,
    validate_decision_provider,
)
from qwenpaw.token_usage.model_wrapper import TokenRecordingModelWrapper
from qwenpaw.utils.model_response import consume_model_response

from .realtime import MODEL, PROVIDER, endpoint, planner_model

logger = logging.getLogger(__name__)


class RouterSlot(ModelSlotConfig):
    provider_id: str = Field(min_length=1)
    model: str = Field(min_length=1)


class RouterModel(RouterSlot):
    provider_name: str
    model_name: str
    image_support: bool | None
    audio_support: bool | None = None
    model_type: Literal["chat", "decision", "realtime"] = "chat"


async def list_router_models() -> list[RouterModel]:
    manager = ProviderManager.get_instance()
    choices = await manager.list_available_chat_models()
    models = [
        RouterModel(
            provider_id=provider.id,
            provider_name=provider.name,
            model=model.id,
            model_name=model.name,
            audio_support=model.supports_audio,
            image_support=(
                False
                if model.supports_image is None
                and model.supports_multimodal is False
                else model.supports_image
            ),
        )
        for provider, model in choices
    ]
    for info in await manager.list_provider_info():
        candidates = [
            model
            for model in (*info.models, *info.extra_models)
            if model.model_type == "decision"
        ]
        if not candidates or (info.is_local and not info.base_url):
            continue
        provider = manager.get_provider(info.id)
        try:
            validate_decision_provider(info.id, provider)
        except TypeSafeEvaluationError:
            continue
        excluded = set(info.hidden_model_ids) | set(info.removed_model_ids)
        models.extend(
            RouterModel(
                provider_id=info.id,
                provider_name=info.name,
                model=model.id,
                model_name=model.name,
                image_support=False,
                model_type="decision",
            )
            for model in {model.id: model for model in candidates}.values()
            if model.id not in excluded and provider.model_available(model)
        )
    if endpoint():
        models = [
            item
            for item in models
            if (item.provider_id, item.model) != (PROVIDER, MODEL)
        ]
        models.append(
            RouterModel(
                provider_id=PROVIDER,
                provider_name="阿里云百炼",
                model=MODEL,
                model_name=MODEL,
                model_type="realtime",
                image_support=True,
                audio_support=True,
            ),
        )
    return models


async def _close_model(model):
    # Explicit slots have no fallback chain. These are the two host wrappers.
    if isinstance(model, RetryChatModel):
        model = model._inner
    if isinstance(model, TokenRecordingModelWrapper):
        model = model._model
    client = getattr(model, "client", None)
    try:
        if aio := getattr(client, "aio", None):
            await close_connection(aio, "PawLive async model client")
        await close_connection(client, "PawLive model client")
    except Exception as exc:
        logger.warning("PawLive model cleanup failed (%s)", type(exc).__name__)


@asynccontextmanager
async def open_model(agent_id: str, selected: RouterSlot):
    if (selected.provider_id, selected.model) == (PROVIDER, MODEL):
        yield planner_model
        return
    config = await load_agent_config_async(agent_id)
    config = config.model_copy(
        update={
            "thinking_level": "off",
            "thinking_budget": None,
            "running": config.running.model_copy(
                update={"llm_retry_enabled": False},
            ),
        },
    )
    model, _ = await create_model_and_formatter_async(
        agent_id=agent_id,
        agent_config=config,
        model_slot_override=selected,
        resize_images_to_max_bytes=True,
    )
    try:
        yield model
    finally:
        await _close_model(model)


@asynccontextmanager
async def open_router_model(agent_id: str, selected: RouterSlot):
    async with open_model(agent_id, selected) as model:
        yield partial(consume_model_response, model)


@asynccontextmanager
async def open_decision_router(selected: RouterSlot):
    provider, model_id = resolve_decision_model(selected)
    provider.validate_model_selection(model_id, "decision")
    model = await provider.as_decision_model_async(
        model_id,
        timeout=8,
        max_retries=0,
    )
    try:
        yield model
    finally:
        await _close_model(model)


def image_block(jpeg_b64: str):
    return DataBlock(
        source=Base64Source(media_type="image/jpeg", data=jpeg_b64),
    )
