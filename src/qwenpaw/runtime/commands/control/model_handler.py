# -*- coding: utf-8 -*-
# pylint:disable=too-many-return-statements
"""Handler for /model command.

The /model command manages model configuration for the current conversation.
"""

from __future__ import annotations

import logging

from ....config.config import ModelSlotConfig
from ....exceptions import ModelNotFoundException, ProviderError
from ....providers.hub_managed import (
    PROVIDER_ID,
    HubModelUnavailableError,
    hub_mode,
    managed_slot,
)
from ....providers.model_selection import (
    global_default_model_slot,
    request_model_override,
    resolve_disabled_provider_fallback,
)
from ....providers.provider_manager import ProviderManager
from ....services.session_thinking import (
    get_session_chat,
    select_chat_model,
)

from ....utils.io_utils import run_sync_io
from ....utils.logging import sanitize_log_value
from .base import BaseControlCommandHandler, ControlContext

logger = logging.getLogger(__name__)


class ModelCommandHandler(BaseControlCommandHandler):
    """Handler for /model command.

    Features:
    - Show current model: /model
    - Show help: /model -h, /model --help, /model help
    - List all models: /model list
    - Switch model: /model <provider_id>:<model_id>
    - Restore the inherited default: /model reset
    - Show model info: /model info <provider_id>:<model_id>

    Usage:
        /model
        /model -h
        /model list
        /model openai:gpt-4o
        /model reset
        /model info anthropic:claude-3-5-sonnet-20241022
    """

    command_name = "/model"
    description = f"Show or switch the current conversation's model"

    async def handle(self, context: ControlContext) -> str:
        """Handle /model command.

        Args:
            context: Control command context

        Returns:
            Response text (success or error message)
        """
        args_str = context.args.get("_raw_args", "").strip()

        if not args_str:
            return await self._show_current_model(context)
        elif args_str.lower() in ("-h", "--help", "help"):
            return self._show_help()
        elif args_str.lower() == "list":
            return await self._list_models(context)
        elif args_str.lower() == "reset":
            return await self._reset_model(context)
        elif args_str.lower() == "info":
            # Handle /model info without model spec
            return (
                "**Missing Model Specification**\n\n"
                "Please specify a model to show information.\n\n"
                "Usage: `/model info <provider>:<model>`\n\n"
                "Example: `/model info openai:gpt-4o`\n"
                "Use `/model list` to see available models."
            )
        elif args_str.lower().startswith("info "):
            model_spec = args_str[5:].strip()
            return await self._show_model_info(context, model_spec)
        else:
            return await self._switch_model(context, args_str)

    def _show_help(self) -> str:
        """Show help information for /model command.

        Returns:
            Formatted help text
        """
        return (
            "**Model Management Commands**\n\n"
            f"Manage the model for this conversation.\n\n"
            "**Available Commands:**\n\n"
            "`/model` - Show current active model\n\n"
            "`/model list` - List all available models\n\n"
            f"`/model <provider>:<model>` - Switch this conversation's "
            f"model\n\n"
            f"`/model reset` - Restore the default model and thinking\n\n"
            "`/model info <provider>:<model>` - Show model information\n\n"
            "`/model help` or `/model -h` - Show this help message\n\n"
            "**Examples:**\n\n"
            "`/model` - Show current model\n\n"
            "`/model list` - List all models\n\n"
            f"`/model openai:gpt-4o` - Use GPT-4o in this conversation\n\n"
            f"`/model reset` - Inherit the default model again\n\n"
            "`/model info openai:gpt-4o` - Show GPT-4o information\n\n\n"
            "**Capability Indicators:**\n\n"
            "🖼️ - Supports image input\n\n"
            "🎥 - Supports video input"
        )

    @staticmethod
    async def _conversation_model(context: ControlContext):
        """Read a request or persisted conversation override, if present."""
        chat = await get_session_chat(context)
        selected, source = select_chat_model(
            chat.meta if chat else None,
            model_override=request_model_override(context.payload),
        )
        return selected, f"{source} override" if source else None

    async def _current_model(
        self,
        context: ControlContext,
        *,
        validate_hub: bool = True,
    ):
        """Report the same effective selection as normal conversation turns."""
        selected, source = await self._conversation_model(context)
        if selected:
            return selected, source
        return await self._default_model(
            context,
            validate_hub=validate_hub,
        )

    @staticmethod
    async def _default_model(
        context: ControlContext,
        *,
        validate_hub: bool = True,
    ) -> tuple[ModelSlotConfig | None, str]:
        """Return the model inherited by a conversation without an override."""
        active = context.workspace.config.active_model

        def _resolve_agent_or_global():
            manager = ProviderManager.get_instance()
            is_hub = hub_mode()
            if active and active.provider_id and active.model:
                if is_hub and active.provider_id == PROVIDER_ID:
                    slot, resolved_source = active, f"agent-specific"
                else:
                    get_provider = getattr(manager, f"get_provider", None)
                    provider = (
                        get_provider(active.provider_id)
                        if callable(get_provider)
                        else None
                    )
                    if provider is not None and not provider.enabled:
                        fallback_slot, _ = resolve_disabled_provider_fallback(
                            manager,
                            is_hub=is_hub,
                            hub_provider_id=PROVIDER_ID,
                        )
                        slot, resolved_source = (
                            fallback_slot,
                            f"global default",
                        )
                    else:
                        slot, resolved_source = active, f"agent-specific"
            else:
                slot = global_default_model_slot(manager, is_hub=is_hub)
                resolved_source = f"global default"
            if (
                validate_hub
                and is_hub
                and slot is not None
                and slot.provider_id == PROVIDER_ID
            ):
                try:
                    slot, _ = managed_slot(slot, explicit=False)
                except HubModelUnavailableError:
                    return None, resolved_source
            return slot, resolved_source

        return await run_sync_io(_resolve_agent_or_global)

    @staticmethod
    async def _unavailable_reason(
        slot: ModelSlotConfig,
    ) -> str | None:
        """Return why a saved session model cannot run, or None if usable."""

        def _check() -> str | None:
            is_hub = hub_mode()
            if is_hub and slot.provider_id == PROVIDER_ID:
                try:
                    managed_slot(slot, explicit=True)
                except HubModelUnavailableError as exc:
                    return exc.message or str(exc)
                return None
            manager = ProviderManager.get_instance()
            get_provider = getattr(manager, f"get_provider", None)
            if not callable(get_provider):
                return None
            try:
                provider = get_provider(slot.provider_id)
            except ProviderError as exc:
                return exc.message or str(exc)
            if provider is None:
                return f"Provider `{slot.provider_id}` not found."
            if not getattr(provider, f"enabled", True):
                return f"Provider `{slot.provider_id}` is disabled."
            validator = getattr(
                provider,
                f"validate_chat_model_override",
                None,
            ) or getattr(provider, f"validate_chat_model", None)
            if callable(validator):
                try:
                    validator(slot.model)
                except (ModelNotFoundException, ProviderError) as exc:
                    return exc.message or str(exc)
            return None

        return await run_sync_io(_check)

    async def _show_current_model(self, context: ControlContext) -> str:
        """Show the current model for this conversation.

        Args:
            context: Control command context

        Returns:
            Formatted response with current model info
        """
        active_model, source = await self._current_model(context)
        if active_model is None or not active_model.provider_id:
            return (
                "**No Active Model**\n\n"
                "No model is currently configured.\n\n"
                "Use `/model list` to see available models, "
                "then use `/model <provider>:<model>` to select one."
            )

        if source == f"session override":
            reason = await self._unavailable_reason(active_model)
            if reason:
                return (
                    f"**Current Model** ({source})\n\n"
                    f"Provider: `{active_model.provider_id}`\n"
                    f"Model: `{active_model.model}`\n\n"
                    f"**Status:** Unavailable — {reason}\n\n"
                    f"Use `/model reset` to restore the default model, "
                    f"or `/model list` and `/model <provider>:<model>` "
                    f"to switch."
                )

        return (
            f"**Current Model** ({source})\n\n"
            f"Provider: `{active_model.provider_id}`\n"
            f"Model: `{active_model.model}` ✓"
        )

    async def _list_models(self, context: ControlContext) -> str:
        """List all available providers and models.

        Args:
            context: Control command context

        Returns:
            Formatted list of all providers and models
        """
        manager = await run_sync_io(ProviderManager.get_instance)
        active_model, _source = await self._current_model(
            context,
            validate_hub=False,
        )

        # Get all provider infos
        all_provider_infos = await manager.list_provider_info()

        # Filter to providers that have at least one available chat model
        available_providers = []
        for provider_info in all_provider_infos:
            excluded = set(provider_info.hidden_model_ids) | set(
                provider_info.removed_model_ids,
            )
            extra_models = list(provider_info.extra_models)
            seen_ids: set[str] = set()
            available_models = []
            for model in list(provider_info.models) + extra_models:
                if model.id in seen_ids:
                    continue
                if (
                    model.model_type == f"chat"
                    and model.id not in excluded
                    and provider_info.model_available(model)
                ):
                    seen_ids.add(model.id)
                    available_models.append(model)
            if not available_models:
                continue
            available_providers.append(
                (
                    provider_info,
                    available_models,
                    {m.id for m in extra_models},
                ),
            )

        if not available_providers:
            return (
                "**No Providers Configured**\n\n"
                "Please configure at least one provider with API key "
                "in the web console."
            )

        # Build response
        lines = ["**Available Models**\n"]

        total_models = 0
        for (
            provider_info,
            all_models,
            extra_model_ids,
        ) in available_providers:
            provider_id = provider_info.id
            provider_name = provider_info.name

            lines.append(f"\n**Provider: {provider_name}** (`{provider_id}`)")

            for model in all_models:
                model_id = model.id

                # Check if this is the active model
                is_active = (
                    active_model is not None
                    and active_model.provider_id == provider_id
                    and active_model.model == model_id
                )

                active_marker = " **[ACTIVE]**" if is_active else ""

                # Add user-added marker
                user_added_marker = (
                    " *(user-added)*" if model_id in extra_model_ids else ""
                )

                # Add multimodal indicators
                indicators = []
                if model.supports_image:
                    indicators.append("🖼️")
                if model.supports_video:
                    indicators.append("🎥")
                indicator_str = " ".join(indicators)
                if indicator_str:
                    indicator_str = f" {indicator_str}"

                lines.append(
                    f"  - `{model_id}`{indicator_str}{user_added_marker}"
                    f"{active_marker}",
                )

                total_models += 1

        lines.append(
            f"\n---\n"
            f"Total: {len(available_providers)} provider(s), "
            f"{total_models} model(s)\n\n"
            f"Use `/model <provider_id>:<model_id>` to switch models.",
        )

        return "\n".join(lines)

    async def _switch_model(
        self,
        context: ControlContext,
        model_spec: str,
    ) -> str:
        """Switch to a different model.

        Args:
            context: Control command context
            model_spec: Model specification in format "provider_id:model_id"

        Returns:
            Success or error message
        """
        # Parse model spec
        if ":" not in model_spec:
            return (
                "**Invalid Format**\n\n"
                "Please use format: `/model <provider>:<model>`\n\n"
                "Example: `/model openai:gpt-4o`\n"
                "Use `/model list` to see available models."
            )

        parts = model_spec.split(":", 1)
        provider_id = parts[0].strip()
        model_id = parts[1].strip()

        if not provider_id or not model_id:
            return (
                "**Invalid Format**\n\n"
                "Provider and model cannot be empty.\n\n"
                "Example: `/model openai:gpt-4o`"
            )

        # Validate provider and model
        is_valid, error_msg = await self._validate_model(
            provider_id,
            model_id,
        )
        if not is_valid:
            return (
                f"**Switch Failed**\n\n"
                f"{error_msg}\n\n"
                f"Use `/model list` to see available models."
            )

        selected = ModelSlotConfig(
            provider_id=provider_id,
            model=model_id,
        )
        try:
            await self._save_session_model(context, selected)
        except Exception:
            logger.exception(f"Failed to switch the conversation model")
            return (
                f"**Switch Failed**\n\n"
                f"Could not save the model for this conversation."
            )

        logger.info(
            f"/model switch: agent={sanitize_log_value(context.agent_id)} "
            f"session={sanitize_log_value(context.session_id)} "
            f"provider={sanitize_log_value(provider_id)} "
            f"model={sanitize_log_value(model_id)}",
        )

        return (
            f"**Model Switched**\n\n"
            f"Provider: `{provider_id}`\n"
            f"Model: `{model_id}`\n\n"
            f"Saved as the model for this conversation."
        )

    async def _reset_model(self, context: ControlContext) -> str:
        """Restore the inherited model and thinking for this conversation."""
        try:
            updated = await self._save_session_model(context, None)
        except Exception:
            logger.exception(f"Failed to reset the conversation model")
            return (
                f"**Reset Failed**\n\n"
                f"Could not reset the model for this conversation."
            )

        if updated:
            logger.info(
                f"/model reset: agent={sanitize_log_value(context.agent_id)} "
                f"session={sanitize_log_value(context.session_id)}",
            )

        summary = (
            f"**Model Reset**\n\n"
            f"This conversation now inherits the default model and thinking."
            if updated
            else f"This conversation already inherits the default model."
        )
        try:
            model, source = await self._default_model(context)
        except ProviderError as exc:
            return f"{summary}\n\nCould not verify the default model: {exc}"
        if not (model and model.provider_id and model.model):
            return f"{summary}\n\nNo default model is configured."
        return (
            f"{summary}\n\nCurrent model ({source}): "
            f"`{model.provider_id}:{model.model}`"
        )

    @staticmethod
    async def _save_session_model(
        context: ControlContext,
        model: ModelSlotConfig | None,
    ) -> bool:
        """Write to the request's chat, creating it only for a selection."""
        manager = getattr(context.workspace, f"chat_manager", None)
        if manager is None or not (context.session_id and context.user_id):
            raise ValueError(f"Missing current conversation identity")

        channel = context.channel.channel if context.channel else None
        if not channel:
            payload = context.payload
            channel = (
                payload.get(f"channel") or payload.get(f"channel_id")
                if isinstance(payload, dict)
                else getattr(payload, f"channel", None)
            )
        channel = channel or f"console"

        chat_id = await manager.get_chat_id_by_session(
            context.session_id,
            channel,
            context.user_id,
        )
        if chat_id is None:
            if model is None:
                return False
            chat = await manager.get_or_create_chat(
                context.session_id,
                context.user_id,
                channel,
            )
            chat_id = chat.id
        elif model is None:
            existing = await manager.get_chat(chat_id)
            if existing is None:
                return False
            runtime = (existing.meta or {}).get(f"runtime_context") or {}
            has_override = runtime.get(f"model") is not None or bool(
                runtime.get(f"thinking"),
            )
            if not has_override:
                return False
        updated = await manager.set_session_model(
            chat_id,
            model.model_dump() if model is not None else None,
        )
        if updated is None:
            raise LookupError(f"Current conversation was removed")
        return True

    async def _show_model_info(  # pylint: disable=unused-argument
        self,
        context: ControlContext,
        model_spec: str,
    ) -> str:
        """Show detailed information about a specific model.

        Args:
            context: Control command context
            model_spec: Model specification in format "provider_id:model_id"

        Returns:
            Detailed model information
        """
        # Parse model spec
        if ":" not in model_spec:
            return (
                "**Invalid Format**\n\n"
                "Please use format: `/model info <provider>:<model>`\n\n"
                "Example: `/model info openai:gpt-4o`"
            )

        parts = model_spec.split(":", 1)
        provider_id = parts[0].strip()
        model_id = parts[1].strip()

        # Get provider and model
        manager = ProviderManager.get_instance()
        provider = await run_sync_io(manager.get_provider, provider_id)

        if not provider:
            return (
                f"**Provider Not Found**\n\n"
                f"Provider `{provider_id}` does not exist.\n\n"
                f"Use `/model list` to see available providers."
            )

        # Find model
        model_info = None
        for model in provider.all_models():
            if model.id == model_id:
                model_info = model
                break

        if not model_info:
            return (
                f"**Model Not Found**\n\n"
                f"Model `{model_id}` not found in provider "
                f"`{provider_id}`.\n\n"
                f"Use `/model list` to see available models."
            )

        # Build detailed info
        lines = [
            "**Model Information**\n",
            f"**Provider:** `{provider_id}` ({provider.name})",
            f"**Model ID:** `{model_info.id}`",
            f"**Model Name:** {model_info.name or model_info.id}",
        ]

        # Multimodal capabilities
        capabilities = []
        if model_info.supports_image:
            capabilities.append("🖼️ Image")
        if model_info.supports_video:
            capabilities.append("🎥 Video")
        if model_info.supports_multimodal is False:
            capabilities.append("📝 Text only")

        if capabilities:
            lines.append(f"**Capabilities:** {', '.join(capabilities)}")

        # Probe source
        if model_info.probe_source:
            probe_source_display = {
                "documentation": "Documentation",
                "api": "API Discovery",
                "probe": "Runtime Probe",
                "probed": "Runtime Probe",
            }.get(model_info.probe_source, model_info.probe_source)
            lines.append(f"**Source:** {probe_source_display}")

        # Provider info
        if provider.base_url:
            lines.append(f"**Base URL:** `{provider.base_url}`")

        lines.append(
            "\n---\n"
            f"Use `/model {provider_id}:{model_id}` to switch to this model.",
        )

        return "\n".join(lines)

    async def _validate_model(
        self,
        provider_id: str,
        model_id: str,
    ) -> tuple[bool, str]:
        """Validate that the provider and chat model are available.

        Args:
            provider_id: Provider ID
            model_id: Model ID

        Returns:
            Tuple of (is_valid, error_message)
        """
        manager = await run_sync_io(ProviderManager.get_instance)

        try:
            provider = await run_sync_io(manager.get_provider, provider_id)
        except ProviderError as exc:
            return False, str(exc)
        if not provider:
            return False, f"Provider `{provider_id}` not found."
        if not provider.enabled:
            return False, f"Provider `{provider_id}` is disabled."

        try:
            provider.validate_chat_model_override(model_id)
        except (ModelNotFoundException, ProviderError) as exc:
            return False, str(exc)
        return True, f""
