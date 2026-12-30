# -*- coding: utf-8 -*-
"""ReMe-backed memory manager for agents.

The public class and registry key keep the historical ``ReMeLight`` naming so
existing agent configs continue to work, but the implementation delegates to
ReMe's application/job framework.
"""

import asyncio
from collections.abc import AsyncIterator
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from inspect import signature
import logging
import os
from contextlib import asynccontextmanager
from functools import partial
from typing import Any, TYPE_CHECKING

from agentscope.message import Msg, TextBlock, ToolResultState
from agentscope.tool import ToolChunk
from jsonschema.exceptions import SchemaError, best_match
from jsonschema.validators import validator_for
from ...utils.json_schema import schema_validator

from .action_provider import (
    MemoryActionProvider,
    MemoryActionResponse,
    MemoryActionResult,
    MemoryActionSpec,
)
from .base_memory_manager import (
    AUTO_MEMORY_WORKER_CLOSE_TIMEOUT_SECONDS,
    AutoMemorySearchOptions,
    BaseMemoryManager,
    MemoryBackendContext,
    memory_registry,
)
from .embedding_model import EmbeddingTestResult
from .prompts import build_memory_guidance_prompt
from .reme_config import AUTO_MEMORY_STEP, get_reme_app_config
from .reme_embedding import (
    EmbeddingReindexUnavailableError,
    MemoryReindexConflictError,
    ReMeEmbedding,
)
from .reme_inbox import (
    RESULT_JOB_NAMES,
    empty_result_body,
    emit_job_result,
    report_tag_failures,
    result_title,
)
from .reme_reranker import (
    call_reranker_api,
    extract_score,
    format_scores_for_header,
    load_reranker_config,
    parse_answer_into_sections,
    rebuild_search_answer_with_expansions,
    reconstruct_answer_from_sections,
    rerank_and_cap_response,
    rerank_search_results,
)
from .reme_tags import (
    MAX_MEMORY_TAG_QUERY_LENGTH,
    list_tag_files,
    require_healthy_tag_index,
)
from ..model_factory import create_model_and_formatter_async
from ...app.inbox_store import append_event as append_inbox_event
from ...app.crons.contracts import ServiceCronJob
from ...config import load_config
from ...config.config import (
    load_agent_config,
    load_agent_config_async,
    update_agent_config_async,
    AgentProfileConfig,
    AutoMemorySearchConfig,
    EmbeddingModelConfig,
    ModelSlotConfig,
    RerankerConfig,
)
from ...exceptions import ProviderError
from ...providers import ProviderManager
from ...providers.fallback_chat_model import (
    FallbackChatModel,
    get_model_identity,
)
from ...utils.io_utils import run_sync_io

if TYPE_CHECKING:
    from agentscope.model import ChatModelBase
    from reme import ReMe
    from reme.application import Response


def _supports_images(model: Any) -> bool:
    return getattr(
        getattr(model, "formatter", None),
        "qwenpaw_supports_image",
        False,
    )


logger = logging.getLogger(__name__)

__all__ = [
    "EmbeddingReindexUnavailableError",
    "MemoryReindexConflictError",
    "ReMeLightMemoryManager",
]

os.environ.setdefault("REME_DISABLE_LOGURU", "true")

NO_MEMORY_RESULTS = "(no memory results)"
INBOX_RESULT_HOOK_KEY = "qwenpaw_memory_result_hook"
_REME_SESSION_ID_HASH_PREFIX = "qpsid_sha256_"
_REME_LLM_ACTIONS = frozenset(
    {"auto_dream", "auto_memory", "daily_paper", "auto_fin"},
)
_HOST_MEMORY_ACTIONS: dict[str, MemoryActionSpec] = {
    "list_tag_files": {
        "description": "List memory files carrying one entity tag.",
        "parameters": {
            "type": "object",
            "properties": {
                "tag": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": MAX_MEMORY_TAG_QUERY_LENGTH,
                },
                "page": {"type": "integer", "minimum": 1},
                "page_size": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                },
            },
            "required": ["tag"],
        },
    },
    "undo_reindex": {
        "description": (
            "Restore the embedding configuration associated with the "
            "current index."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}
_REQUIRED_REME_VERSION = "0.4.2.0"


def _consume_detached_task_result(task: asyncio.Task[Any]) -> None:
    """Consume a timed-out lifecycle task once cancellation finishes."""
    if task.cancelled():
        return
    try:
        task.exception()
    except asyncio.CancelledError:
        pass


def _validate_reme_action_kwargs(
    action: str,
    parameters: dict[str, Any],
    kwargs: dict[str, Any],
) -> None:
    """Validate action arguments against the job's public JSON Schema."""
    schema = deepcopy(parameters)
    schema.setdefault("type", "object")
    # Memory actions have a strict keyword-only boundary even when a ReMe job
    # omits JSON Schema's permissive additionalProperties default.
    schema.setdefault("additionalProperties", False)
    validator_type = validator_for(schema)
    try:
        validator_type.check_schema(schema)
    except SchemaError as exc:
        raise RuntimeError(
            f"Memory action '{action}' exposes an invalid JSON Schema: "
            f"{exc.message}",
        ) from exc

    error = best_match(
        schema_validator(schema, validator_class=validator_type).iter_errors(
            kwargs,
        ),
    )
    if error is None:
        return
    location = "".join(f"[{part!r}]" for part in error.absolute_path)
    if location:
        location = f" at {location}"
    message = (
        f"Invalid arguments for memory action '{action}'{location}: "
        f"{error.message}"
    )
    if (
        error.validator == "type"
        and error.validator_value in ("array", "object")
        and isinstance(error.instance, str)
    ):
        example = (
            '["tag"]'
            if error.validator_value == "array"
            else '{"key":"value"}'
        )
        key = ".".join(map(str, error.absolute_path))
        message += f" Use JSON in single quotes: {key}='{example}'."
    raise ValueError(message)


class _ReMeContractError(RuntimeError):
    """Installed ReMe does not implement QwenPaw's pinned integration API."""


def _load_validated_reme_app() -> type:
    """Load the single supported ReMe contract or fail with one clear error."""
    import reme  # type: ignore
    from reme import ReMe as ReMeApp  # type: ignore
    from reme.components.file_store import LocalFileStore  # type: ignore
    from reme.steps.index.watch_changes import WatchChangesStep  # type: ignore

    if reme.__version__ != _REQUIRED_REME_VERSION:
        raise _ReMeContractError(
            "QwenPaw requires "
            f"reme-ai=={_REQUIRED_REME_VERSION}, found {reme.__version__}",
        )
    if "watch_mode" not in signature(WatchChangesStep.__init__).parameters:
        raise _ReMeContractError(
            "QwenPaw requires ReMe with watch_mode support. "
            f"Reinstall reme-ai=={_REQUIRED_REME_VERSION} from PyPI.",
        )
    required = {
        "ReMe.run_job": getattr(ReMeApp, "run_job", None),
        "ReMe.update_component": getattr(ReMeApp, "update_component", None),
        "LocalFileStore.require_embedding_rebuild": getattr(
            LocalFileStore,
            "require_embedding_rebuild",
            None,
        ),
        "LocalFileStore.reindex": getattr(LocalFileStore, "reindex", None),
        "LocalFileStore.resume_embedding": getattr(
            LocalFileStore,
            "resume_embedding",
            None,
        ),
    }
    missing = [name for name, value in required.items() if not callable(value)]
    if missing:
        raise _ReMeContractError(
            "Installed ReMe is missing required integration APIs: "
            + ", ".join(missing),
        )
    return ReMeApp


def _create_reme_app(config):
    """Register host steps on this app before ReMe resolves jobs at start."""
    app_type = _load_validated_reme_app()
    from .reme_history import QwenPawAutoMemoryStep

    app = app_type(**config)
    app.context.registry.register(QwenPawAutoMemoryStep, AUTO_MEMORY_STEP)
    return app


def _to_reme_session_id(session_id: str) -> str:
    """Return a fixed-length, cross-platform ReMe storage identifier.

    ReMe uses the value as a filename component. Hashing the exact UTF-8 bytes
    avoids case-folding and Unicode-normalization collisions on Windows and
    default macOS filesystems, while leaving a stable budget for directories
    and ReMe's filename suffixes.

    Legacy dialog files are intentionally not migrated: upgraded sessions
    start a new hashed dialog, leaving old JSONL files untouched and orphaned.
    Previously extracted long-term memories may remain available through the
    existing memory store or index.
    """
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
    return f"{_REME_SESSION_ID_HASH_PREFIX}{digest}"


def _tool_chunk(text: str, *, ok: bool = True) -> ToolChunk:
    return ToolChunk(
        is_last=True,
        state=ToolResultState.SUCCESS if ok else ToolResultState.ERROR,
        content=[TextBlock(type="text", text=text)],
    )


@dataclass(frozen=True, kw_only=True)
class _ReMeSearchOptions(AutoMemorySearchOptions):
    config: AutoMemorySearchConfig


_ACKNOWLEDGEMENTS = frozenset(
    {"ok", "okay", "thanks", "thank you", "可以", "好的", "收到", "谢谢"},
)


def _shorten_recall(results: list[dict], budget: int) -> str:
    """Reserve every source before distributing bytes among excerpts."""
    parts = []
    for hit in results:
        body = hit["text"].strip()
        if body:
            label = f"[{hit['path']}:{hit['start_line']}-{hit['end_line']}]"
            parts.append((label, body.encode("utf-8")))
    if not parts:
        return ""

    # Each hit needs a newline after its label and between adjacent hits.
    available = budget - sum(len(label.encode()) + 2 for label, _ in parts) + 1
    if available < 7 * len(parts):  # One UTF-8 code point and an ellipsis.
        return ""

    excerpts = [""] * len(parts)
    # Short hits donate their spare bytes without changing result order.
    order = sorted(range(len(parts)), key=lambda i: len(parts[i][1]))
    for remaining, index in zip(range(len(parts), 0, -1), order):
        label, data = parts[index]
        limit = available // remaining
        if len(data) > limit:
            text = data[: limit - 3].decode("utf-8", errors="ignore") + "…"
        else:
            text = data.decode("utf-8")
        excerpts[index] = f"{label}\n{text}"
        available -= len(text.encode())
    return "\n".join(excerpts)


@memory_registry.register("remelight", label="ReMe Light")
# pylint: disable-next=too-many-public-methods
class ReMeLightMemoryManager(BaseMemoryManager, MemoryActionProvider):
    """Memory manager backed by ReMe.

    ReMe uses the QwenPaw workspace root as its vault.  Daily memory,
    digest memory, search, auto-memory, and auto-dream are executed through
    ReMe jobs.
    """

    def __init__(
        self,
        working_dir: str | None = None,
        agent_id: str | None = None,
        *,
        context: MemoryBackendContext | None = None,
    ):
        super().__init__(
            working_dir=working_dir,
            agent_id=agent_id,
            context=context,
        )
        working_dir = self.working_dir
        agent_id = self.agent_id
        self._reme: "ReMe | None" = None
        self._reindex_active = False
        self._llm_job_lock = asyncio.Lock()
        self._lifecycle_writer_lock = asyncio.Lock()
        self._lifecycle_condition = asyncio.Condition()
        self._active_reme_jobs = 0
        self._lifecycle_operation: str | None = None
        self._tested_embedding: tuple[tuple[Any, ...], Any] | None = None
        self._active_embedding_config: EmbeddingModelConfig | None = None
        # Reranker config is not cached here; load_agent_config() already
        # provides mtime-based caching, so every call reads fresh data.
        logger.info(
            "ReMeLightMemoryManager init: agent_id=%s working_dir=%s",
            agent_id,
            working_dir,
        )

        self._initialize_reme()

    def _initialize_reme(self) -> None:
        """Build the embedded ReMe application from persisted config."""

        try:
            agent_config: AgentProfileConfig = load_agent_config(self.agent_id)
            memory_config = agent_config.running.reme_light_memory_config
            self._active_embedding_config = (
                memory_config.embedding_model_config.model_copy(deep=True)
            )
            global_config = load_config()
            self._reme = _create_reme_app(
                get_reme_app_config(
                    working_dir=self.working_dir,
                    agent_config=agent_config,
                    user_timezone=getattr(
                        global_config,
                        "user_timezone",
                        None,
                    ),
                ),
            )
            self._install_reme_result_hook()
        except _ReMeContractError:
            raise
        except Exception as exc:
            logger.warning("ReMe import failed; memory disabled: %s", exc)

    async def start(self) -> None:
        """Start the embedded ReMe application."""
        if self._reme is None:
            return

        try:
            await self._update_qwenpaw_model()
        except ProviderError as exc:
            # A fresh installation has no active model until onboarding is
            # complete.  ReMe's provider-free jobs (for example BM25 reindex)
            # must still be available in that state.  Jobs that require an
            # LLM refresh the injected model immediately before execution.
            logger.info(
                "ReMe starting without an active QwenPaw model for agent "
                "'%s': %s",
                self.agent_id,
                exc,
            )
        try:
            await self._reme.start()
            logger.info(
                "ReMe memory manager started for agent '%s'",
                self.agent_id,
            )
        except Exception:
            logger.exception("ReMe start failed")
            return

    async def close(self) -> bool:
        """Close the worker and ReMe within one shared deadline."""
        loop = asyncio.get_running_loop()
        timeout = AUTO_MEMORY_WORKER_CLOSE_TIMEOUT_SECONDS
        deadline = loop.time() + timeout

        # The worker may itself hold a ReMe lease. Stop it before waiting for
        # all leases, otherwise close could wait forever before reaching the
        # worker's bounded shutdown path.
        if not await self._shutdown_auto_memory_worker(timeout=timeout):
            return False

        async def close_reme() -> bool:
            async with self._exclusive_reme_lifecycle("close"):
                return await self._close_reme_unlocked(
                    shutdown_worker=False,
                )

        close_task = asyncio.create_task(close_reme())
        done, _pending = await asyncio.wait(
            {close_task},
            timeout=max(0.0, deadline - loop.time()),
        )
        if not done:
            close_task.cancel()
            close_task.add_done_callback(_consume_detached_task_result)
            logger.error(
                "ReMe did not close within %.1fs: agent_id=%s",
                timeout,
                self.agent_id,
            )
            return False
        return close_task.result()

    async def _close_reme_unlocked(
        self,
        *,
        shutdown_worker: bool = True,
    ) -> bool:
        """Close ReMe after the caller has quiesced all ReMe jobs."""
        logger.info(
            "ReMeLightMemoryManager closing: agent_id=%s",
            self.agent_id,
        )

        worker_stopped = True
        if shutdown_worker:
            worker_stopped = await self._shutdown_auto_memory_worker()
            if not worker_stopped:
                return False

        if self._reme is not None:
            try:
                await self._reme.close()
            except Exception:
                logger.exception("ReMe close failed")
                return False

        self._reme = None
        return worker_stopped

    @asynccontextmanager
    async def _reme_job_lease(self):
        """Keep the current ReMe generation alive for one complete job."""
        async with self._lifecycle_condition:
            await self._lifecycle_condition.wait_for(
                lambda: self._lifecycle_operation is None,
            )
            self._active_reme_jobs += 1
        try:
            yield
        finally:
            async with self._lifecycle_condition:
                self._active_reme_jobs -= 1
                if self._active_reme_jobs == 0:
                    self._lifecycle_condition.notify_all()

    @asynccontextmanager
    async def _exclusive_reme_lifecycle(self, operation: str):
        """Quiesce jobs and exclusively mutate the shared ReMe generation."""
        async with self._lifecycle_writer_lock:
            async with self._lifecycle_condition:
                self._lifecycle_operation = operation
            try:
                async with self._lifecycle_condition:
                    await self._lifecycle_condition.wait_for(
                        lambda: self._active_reme_jobs == 0,
                    )
                yield
            finally:
                async with self._lifecycle_condition:
                    self._lifecycle_operation = None
                    self._lifecycle_condition.notify_all()

    def get_memory_prompt(self) -> str:
        """Return memory guidance for system prompt injection."""
        agent_config = load_agent_config(self.agent_id)
        cfg = agent_config.running.reme_light_memory_config
        return build_memory_guidance_prompt(
            agent_config.language,
            memory_search_enabled=cfg.memory_search_enabled,
            memory_tags_enabled=cfg.auto_memory_generate_tags,
            daily_dir=getattr(cfg, "daily_dir", "memory"),
            digest_dir=getattr(cfg, "digest_dir", "digest"),
        )

    def _load_memory_config(self) -> Any:
        """Return ReMe Light memory configuration."""
        agent_config = load_agent_config(self.agent_id)
        return agent_config.running.reme_light_memory_config

    def list_memory_tools(self) -> list:
        """Add tag discovery when search and tag generation are enabled."""
        tools = super().list_memory_tools()
        if tools and self._load_memory_config().auto_memory_generate_tags:
            tools.append(self.memory_list_tags)
        return tools

    def list_cron_jobs(self) -> list[ServiceCronJob]:
        """Declare the scheduled maintenance jobs supported by ReMe."""
        if self._reme is None or not getattr(self._reme, "is_started", False):
            return []

        cfg = self._load_memory_config()
        jobs: list[ServiceCronJob] = []
        if cfg.dream_cron_enabled and cfg.dream_cron:
            jobs.append(
                ServiceCronJob(
                    key="dream",
                    cron=cfg.dream_cron,
                    callback=partial(
                        self._run_scheduled_action,
                        "auto_dream",
                    ),
                    misfire_grace_seconds=600,
                    jitter_seconds=60,
                ),
            )

        if cfg.daily_paper_cron_enabled and cfg.daily_paper_cron:
            jobs.append(
                ServiceCronJob(
                    key="daily-paper",
                    cron=cfg.daily_paper_cron,
                    callback=partial(
                        self._run_scheduled_action,
                        "daily_paper",
                    ),
                    misfire_grace_seconds=600,
                ),
            )
        if cfg.auto_fin_cron_enabled and cfg.auto_fin_cron:
            jobs.append(
                ServiceCronJob(
                    key="auto-fin",
                    cron=cfg.auto_fin_cron,
                    callback=partial(
                        self._run_scheduled_action,
                        "auto_fin",
                    ),
                    misfire_grace_seconds=600,
                ),
            )
        return jobs

    def is_memory_search_enabled(self) -> bool:
        """Return whether the agent-facing search tool is enabled."""
        return bool(self._load_memory_config().memory_search_enabled)

    def get_auto_memory_interval(self) -> int:
        """Return ReMe light auto-memory cadence from agent config."""
        agent_config = load_agent_config(self.agent_id)
        interval = (
            agent_config.running.reme_light_memory_config.auto_memory_interval
        )
        if interval is None:
            return 0
        return int(interval)

    async def get_auto_memory_search_options(
        self,
    ) -> AutoMemorySearchOptions | None:
        """Return configured ReMe automatic recall settings."""
        agent_config = await load_agent_config_async(self.agent_id)
        memory_config = agent_config.running.reme_light_memory_config
        search_config = memory_config.auto_memory_search_config
        if not search_config.enabled:
            return None
        return _ReMeSearchOptions(
            config=search_config,
            max_results=max(1, int(search_config.max_results)),
            estimate_divisor=self._resolve_token_estimate_divisor(
                agent_config,
            ),
        )

    async def _update_qwenpaw_model(
        self,
        *,
        require_image_support: bool = False,
    ) -> "ChatModelBase | None":
        """Inject the memory-writing model into ReMe's default LLM component.

        Uses the optional ``memory_model`` slot when configured, so memory
        jobs (auto-memory / auto-dream / daily-paper / auto-fin) can run on
        a lighter model than the agent's chat model.  Falls back to the
        agent's main model when the configured slot is unavailable.
        """
        if self._reme is None:
            return None

        try:
            agent_config = await load_agent_config_async(self.agent_id)
        except Exception as exc:
            # The factory already tolerates unreadable agent configuration
            # and may still resolve a usable global model. Preserve that path.
            logger.warning(
                "Unable to read memory model config for agent '%s'; "
                "using the default model factory: %s",
                self.agent_id,
                exc,
            )
            agent_config = None
        memory_slot = (
            await run_sync_io(self._memory_model_slot, agent_config)
            if agent_config is not None
            else None
        )
        model_kwargs: dict[str, Any] = {
            "agent_config": agent_config,
            "require_image_support": require_image_support,
            "resize_images_to_max_bytes": True,
        }
        try:
            main_model, _ = await create_model_and_formatter_async(
                self.agent_id,
                **model_kwargs,
            )
        except Exception as exc:
            if memory_slot is None:
                raise
            logger.warning(
                "Main model unavailable for agent '%s'; trying the "
                "dedicated memory model without a main-model fallback: %s",
                self.agent_id,
                exc,
            )
            main_model = None
        model = main_model
        if memory_slot is not None and (
            main_model is None
            or get_model_identity(main_model)
            != (
                memory_slot.provider_id,
                memory_slot.model,
            )
        ):
            try:
                memory_model, _ = await create_model_and_formatter_async(
                    self.agent_id,
                    model_slot_override=memory_slot,
                    **model_kwargs,
                )
            except Exception as exc:
                if main_model is None:
                    raise
                # Provider SDKs can reject credentials during construction
                # with ValueError, before model-call fallback exists.
                logger.warning(
                    "Memory model '%s:%s' unavailable; using the agent's "
                    "main model for memory jobs: %s",
                    memory_slot.provider_id,
                    memory_slot.model,
                    exc,
                )
            else:
                memory_identity = get_model_identity(memory_model)
                if (
                    main_model is not None
                    and memory_identity == get_model_identity(main_model)
                ):
                    # Provider aliases/case can resolve to the same primary.
                    # Reuse its original chain and fallback-trigger policy.
                    model = main_model
                else:
                    fallback = main_model
                    if (
                        fallback is not None
                        and require_image_support
                        and _supports_images(memory_model)
                        and not _supports_images(fallback)
                    ):
                        # Never send memory images to a text-only main model.
                        fallback = None
                    if isinstance(fallback, FallbackChatModel):
                        fallback = fallback.without_models({memory_identity})
                    model = (
                        FallbackChatModel(
                            [memory_model, fallback],
                            fallback_on_any_error=True,
                        )
                        if fallback is not None
                        else memory_model
                    )
        await self._reme.update_component(
            "as_llm",
            "default",
            model=model,
        )
        return model

    async def _prepare_auto_memory_job(
        self,
        kwargs: dict[str, Any],
    ) -> str:
        """Inject the model, update image kwargs, and select the memory job.

        The caller holds the LLM job lock through preparation and execution.
        """
        config = await run_sync_io(self._load_memory_config)
        enabled = bool(config.auto_memory_include_images)
        requested = kwargs.get("include_images", True) is not False
        has_images = any(
            isinstance(block, dict)
            and isinstance(block.get("source"), dict)
            and str(block["source"].get("media_type", "")).startswith("image/")
            for message in kwargs.get("messages") or []
            if isinstance(message, dict)
            for block in message.get("content") or []
        )
        model = await self._update_qwenpaw_model(
            require_image_support=enabled and requested and has_images,
        )
        # Inspect the exact job model, including its image-safe fallbacks.
        supports_images = _supports_images(model)
        kwargs["include_images"] = enabled and supports_images and requested
        if has_images:
            logger.info(
                "ReMe auto-memory images: include_images=%s enabled=%s "
                "model_supports_images=%s requested=%s model=%s",
                kwargs["include_images"],
                enabled,
                supports_images,
                requested,
                getattr(model, "model_key", None)
                or getattr(model, "model", "unknown"),
            )
        return (
            "auto_memory_with_tags"
            if config.auto_memory_generate_tags
            else "auto_memory"
        )

    def _memory_model_slot(
        self,
        agent_config: AgentProfileConfig,
    ) -> ModelSlotConfig | None:
        """Return the configured memory-writing model slot, if any.

        A bare model name (empty ``provider_id``) inherits the provider of
        the agent's main model.  Returns ``None`` when no usable slot is
        configured.
        """
        slot = agent_config.running.reme_light_memory_config.memory_model
        if slot is None or not slot.model.strip():
            if slot is not None:
                logger.warning(
                    "Ignoring unusable memory_model %r for agent '%s'",
                    slot.model_dump(),
                    self.agent_id,
                )
            return None
        if slot.provider_id.strip():
            return slot
        active_model = agent_config.active_model
        provider_id = active_model.provider_id if active_model else ""
        if not provider_id:
            # Inherit the saved provider, without validating the main model.
            # In Hub mode that model may be stale while memory is healthy.
            global_model = ProviderManager.get_instance().active_model
            provider_id = global_model.provider_id if global_model else ""
        if not provider_id:
            logger.warning(
                "Memory model '%s' has no provider and the agent's main "
                "model does not resolve one; using the main model instead",
                slot.model,
            )
            return None
        return ModelSlotConfig(
            provider_id=provider_id,
            model=slot.model.strip(),
        )

    async def test_and_stage_embedding(
        self,
        config: EmbeddingModelConfig,
    ) -> EmbeddingTestResult:
        return await self._embedding_service().test_and_stage(config)

    def _embedding_service(self) -> ReMeEmbedding:
        return ReMeEmbedding(
            self,
            load_agent_config=load_agent_config_async,
            update_agent_config=update_agent_config_async,
        )

    async def _reload_embedding_config_unlocked(self) -> bool:
        """Recreate embedded ReMe while the caller owns the lifecycle lock."""
        if not await self._close_reme_unlocked(shutdown_worker=False):
            return False
        await run_sync_io(self._initialize_reme)
        await self.start()
        self._tested_embedding = None
        return self._reme is not None and bool(
            getattr(self._reme, "is_started", False),
        )

    async def apply_tested_embedding(
        self,
        config: EmbeddingModelConfig,
    ) -> bool:
        return await self._embedding_service().apply_staged(config)

    async def reload_embedding_config(self) -> bool:
        """Recreate ReMe when embedding components cannot be hot-updated.

        Workspace reloads reuse this manager, so first-time enablement and
        disabling must rebuild only the embedded ReMe application instead of
        replacing the whole memory service on every workspace reload.
        """
        async with self._exclusive_reme_lifecycle("embedding-reload"):
            return await self._reload_embedding_config_unlocked()

    async def _require_embedding_rebuild(self) -> None:
        """Keep vector search disabled in the active ReMe instance."""
        file_store = await self._reme.update_component(
            "file_store",
            "default",
        )
        await file_store.require_embedding_rebuild()

    async def _run_reme_job(
        self,
        name: str,
        /,
        *,
        needs_llm: bool = False,
        raise_on_error: bool = False,
        lifecycle_locked: bool = False,
        **kwargs: Any,
    ) -> "Response | None":
        """Run one embedded ReMe job.

        Args:
            name: Job name registered in the embedded ReMe config.
            needs_llm: Refresh the injected QwenPaw model before running.
            raise_on_error: Propagate an execution failure instead of
                flattening it into ``None``.  Callers that report failures to
                the user should set this, so that ``None`` keeps its single
                remaining meaning of "ReMe is not started".

        Returns:
            The job response, or ``None`` when ReMe is not started -- and,
            unless ``raise_on_error`` is set, also when the job raised.
        """
        if lifecycle_locked:
            return await self._run_reme_job_unlocked(
                name,
                needs_llm=needs_llm,
                raise_on_error=raise_on_error,
                **kwargs,
            )
        async with self._reme_job_lease():
            return await self._run_reme_job_unlocked(
                name,
                needs_llm=needs_llm,
                raise_on_error=raise_on_error,
                **kwargs,
            )

    async def _run_reme_job_unlocked(
        self,
        name: str,
        /,
        *,
        needs_llm: bool = False,
        raise_on_error: bool = False,
        **kwargs: Any,
    ) -> "Response | None":
        """Run a job while the caller holds a lifecycle lease."""
        if self._reme is None or not getattr(self._reme, "is_started", False):
            logger.debug("ReMe job skipped; app not started: %s", name)
            return None
        try:
            if needs_llm or name == "auto_memory":
                # The injected LLM is shared by all ReMe jobs. Keep it stable
                # through option selection and the complete job, including
                # Auto-Tag's follow-up calls. Searches need no model lease.
                async with self._llm_job_lock:
                    job_name = name
                    if name == "auto_memory":
                        job_name = await self._prepare_auto_memory_job(kwargs)
                    else:
                        await self._update_qwenpaw_model()
                    response = await self._reme.run_job(job_name, **kwargs)
            else:
                response = await self._reme.run_job(name, **kwargs)
            if name in RESULT_JOB_NAMES:
                report_tag_failures(response)
            await self._append_reme_job_result_to_inbox(
                name,
                response=response,
                kwargs=kwargs,
            )
            return response
        except Exception:
            logger.exception("ReMe job failed: %s", name)
            if raise_on_error:
                raise
            return None

    def _install_reme_result_hook(self) -> None:
        """Expose QwenPaw inbox delivery to ReMe background steps."""
        if self._reme is None:
            return
        context = getattr(self._reme, "context", None)
        metadata = getattr(context, "metadata", None)
        if not isinstance(metadata, dict):
            logger.debug("ReMe result hook skipped; metadata unavailable")
            return
        metadata[INBOX_RESULT_HOOK_KEY] = self._handle_reme_result_hook

    async def _handle_reme_result_hook(
        self,
        *,
        job_name: str,
        response: "Response",
        kwargs: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Handle result notifications emitted from ReMe background steps."""
        del metadata
        await self._append_reme_job_result_to_inbox(
            job_name,
            response=response,
            kwargs=kwargs or {},
        )

    async def _append_reme_job_result_to_inbox(
        self,
        name: str,
        *,
        response: "Response",
        kwargs: dict[str, Any],
    ) -> bool:
        if name not in RESULT_JOB_NAMES:
            return False
        memory_config = await run_sync_io(self._load_memory_config)
        return await emit_job_result(
            agent_id=self.agent_id,
            memory_config=memory_config,
            name=name,
            response=response,
            kwargs=kwargs,
            append_event=append_inbox_event,
        )

    @staticmethod
    def _inbox_result_title(name: str) -> str:
        return result_title(name)

    @staticmethod
    def _empty_inbox_result_body(name: str) -> str:
        return empty_result_body(name)

    async def memory_search(
        self,
        query: str,
        max_results: int = 5,
        min_score: float = 0,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> ToolChunk:
        """Search memory files semantically.

        Use this tool before answering questions about prior work,
        decisions, dates, people, preferences, or todos. Returns top
        relevant snippets with file paths and line numbers.

        When a reranker is configured and enabled, this over-fetches
        (``max_results × candidate_multiplier``), reranks the candidates,
        caps back to ``max_results``, and rebuilds the answer text.

        Args:
            query (`str`):
                The semantic search query to find relevant memory snippets.
            max_results (`int`, optional):
                Maximum number of search results to return. Defaults to 5.
            min_score (`float`, optional):
                Minimum relevance score for results. Defaults to 0; keep this
                at 0 in normal use because ReMe search may mix BM25 and fused
                scores with different scales, and raising it can hide valid
                keyword matches.
            tags (`list[str]`, optional):
                Entity tags to filter by. Omit to search all memories;
                use memory_list_tags to discover existing tag names.

        Returns:
            `ToolResponse`:
                Search results formatted with paths, line numbers, and
                content.
        """
        del kwargs
        query = query.strip()
        if not query:
            return _tool_chunk("Error: query cannot be empty", ok=False)

        response = await self._search_response(
            "search",
            query,
            max_results,
            min_score,
            tags,
        )
        if response is None:
            return _tool_chunk("ReMe is not started.", ok=False)

        answer = str(response.answer or "").strip()
        if not answer:
            answer = NO_MEMORY_RESULTS
        return _tool_chunk(answer, ok=response.success)

    async def _search_response(
        self,
        job: str,
        query: str,
        max_results: int,
        min_score: float = 0,
        tags: list[str] | None = None,
    ) -> "Response | None":
        reranker_config = await self._get_reranker_config()
        cap = max(1, max_results)

        # Over-fetch when reranker is enabled: take N * multiplier
        # candidates, rerank, then return top-N.
        effective_limit = (
            cap * reranker_config.candidate_multiplier
            if reranker_config
            else cap
        )

        tag_filter: dict[str, Any] = {"tags": tags} if tags is not None else {}
        response = await self._run_reme_job(
            job,
            query=query,
            limit=effective_limit,
            min_score=max(0.0, min_score),
            **tag_filter,
        )
        if response is None:
            return None
        await self._rerank_and_cap_response(
            query,
            response,
            cap,
            reranker_config,
        )

        return response

    async def _search_for_auto_memory(
        self,
        *,
        query: str,
        options: AutoMemorySearchOptions,
    ) -> ToolChunk | None:
        if not isinstance(options, _ReMeSearchOptions):
            return await super()._search_for_auto_memory(
                query=query,
                options=options,
            )
        cfg = options.config
        if (
            cfg.skip_acknowledgements
            and query.casefold().rstrip(".!。！ ").strip() in _ACKNOWLEDGEMENTS
        ):
            return None

        shared_budget = getattr(super(), "_auto_search_result_budget", None)
        if shared_budget is not None:
            budget = shared_budget(
                query=query,
                max_results=options.max_results,
                estimate_divisor=options.estimate_divisor,
                max_context_bytes=cfg.max_context_bytes,
            )
        else:
            # Same conservative wrapper allowance as the shared helper
            # proposed in #9339, including the empty-result placeholder.
            wrapper = self._build_auto_memory_search_msg(
                query=query,
                max_results=options.max_results,
                text="",
                estimate_divisor=options.estimate_divisor,
            )
            overhead = sum(len(b.hint.encode()) for b in wrapper.content)
            budget = cfg.max_context_bytes - overhead
        if budget <= 0:
            return None

        response = await self._search_response(
            "search" if cfg.expand_links else "auto_search",
            query,
            options.max_results,
        )
        if response is None or not response.success:
            return None
        text = str(response.answer or "").strip()
        if len(text.encode()) > budget:
            # Drop link expansion before shortening the original hits.
            text = _shorten_recall(
                response.metadata.get("results", []),
                budget,
            )
        return _tool_chunk(text) if text else None

    async def memory_list_tags(
        self,
        page: int = 1,
        page_size: int = 100,
    ) -> ToolChunk:
        """List entity tags and file counts before filtering memory_search.

        Args:
            page (`int`): 1-based page number.
            page_size (`int`): Number of tags per page, between 1 and 1000.
        """
        response = await self.run_action(
            "list_tags",
            page=page,
            page_size=page_size,
        )
        if response is None:
            return _tool_chunk("ReMe is not started.", ok=False)
        answer = response.answer
        text = (
            answer
            if isinstance(answer, str)
            else json.dumps(answer, ensure_ascii=False)
        )
        return _tool_chunk(text, ok=response.success)

    # ── reranker helpers ──────────────────────────────────────────────

    async def _rerank_and_cap_response(
        self,
        query: str,
        response: "Response",
        cap: int,
        reranker_config: RerankerConfig | None,
    ) -> None:
        await rerank_and_cap_response(
            query,
            response,
            cap,
            reranker_config,
            self._rerank_search_results,
        )

    async def _rerank_search_results(
        self,
        query: str,
        response: "Response",
        config: RerankerConfig,
    ) -> None:
        await rerank_search_results(
            query,
            response,
            config,
            self._call_reranker_api,
        )

    @staticmethod
    def _format_scores_for_header(
        score: float,
        scores: dict[str, float],
    ) -> str:
        return format_scores_for_header(score, scores)

    @staticmethod
    def _extract_score(result: dict) -> float:
        return extract_score(result)

    @staticmethod
    def _rebuild_search_answer_with_expansions(
        results: list[dict],
        link_expansion: dict[str, dict],
    ) -> str:
        return rebuild_search_answer_with_expansions(results, link_expansion)

    @staticmethod
    def _parse_answer_into_sections(answer: str) -> dict[str, str]:
        return parse_answer_into_sections(answer)

    @staticmethod
    def _reconstruct_answer_from_sections(
        sections: dict[str, str],
        results: list[dict],
    ) -> str:
        return reconstruct_answer_from_sections(sections, results)

    async def _get_reranker_config(self) -> RerankerConfig | None:
        return await load_reranker_config(self.agent_id)

    async def _call_reranker_api(  # pylint: disable=too-many-return-statements
        self,
        query: str,
        documents: list[str],
        config: RerankerConfig,
    ) -> list[int] | None:
        return await call_reranker_api(query, documents, config)

    async def auto_memory(
        self,
        messages: list[Msg],
        **kwargs: Any,
    ) -> str:
        """Persist conversation messages through ReMe auto-memory."""
        if not messages:
            return ""
        messages = self._messages_without_auto_memory_search(messages)
        if not messages:
            return ""

        session_id = str(kwargs.get("session_id") or "")
        if not session_id:
            logger.warning(
                "ReMe auto-memory skipped; session_id is empty: "
                "agent_id=%s messages=%s",
                self.agent_id,
                len(messages),
            )
            return ""

        response = await self._run_reme_job(
            "auto_memory",
            needs_llm=True,
            messages=[message.model_dump(mode="json") for message in messages],
            session_id=_to_reme_session_id(session_id),
            memory_hint=str(kwargs.get("memory_hint") or ""),
            include_images=kwargs.get("include_images") is not False,
        )
        if response is None:
            return ""
        return str(response.answer or "")

    async def list_actions(self) -> dict[str, MemoryActionSpec]:
        """Describe every memory action currently available to callers."""
        async with self._reme_job_lease():
            reme = self._reme
            if reme is None or not getattr(reme, "is_started", False):
                return {}
            jobs = getattr(getattr(reme, "context", None), "jobs", {})
            actions: dict[str, MemoryActionSpec] = {
                name: {
                    "description": str(getattr(job, "description", "") or ""),
                    "parameters": deepcopy(
                        dict(getattr(job, "parameters", {}) or {}),
                    ),
                }
                for name, job in jobs.items()
                if getattr(job, "enable_serve", True)
            }
            actions.update(deepcopy(_HOST_MEMORY_ACTIONS))
            return actions

    async def run_action(
        self,
        action: str,
        **kwargs: Any,
    ) -> MemoryActionResult | None:
        """Validate and execute one available memory action."""
        if action not in {"reindex", "undo_reindex"}:
            return await self._run_action_impl(action, **kwargs)
        async with self._reindex_maintenance_guard():
            return await self._run_action_impl(action, **kwargs)

    async def _run_action_impl(
        self,
        action: str,
        **kwargs: Any,
    ) -> MemoryActionResult | None:
        async with self._reme_job_lease():
            reme = self._reme
            if reme is None or not getattr(reme, "is_started", False):
                return None
            if action in _HOST_MEMORY_ACTIONS:
                parameters = _HOST_MEMORY_ACTIONS[action]["parameters"]
            else:
                jobs = getattr(getattr(reme, "context", None), "jobs", {})
                job = jobs.get(action)
                if job is None or not getattr(job, "enable_serve", True):
                    raise ValueError(
                        f"Unknown or unavailable memory action: {action}",
                    )
                parameters = dict(getattr(job, "parameters", {}) or {})
            _validate_reme_action_kwargs(
                action,
                parameters,
                kwargs,
            )
            if action == "list_tag_files":
                return MemoryActionResponse(
                    success=True,
                    answer=await list_tag_files(reme, **kwargs),
                )
            if action == "list_tags":
                # ReMe 0.4.2.0 raises a plain RuntimeError from the tag index,
                # so the route answered the list view with the old flat 503
                # while the file view already carried the structured detail.
                # Fail both entry points through the same dedicated error.
                require_healthy_tag_index(reme)
            if action not in {"reindex", "undo_reindex"}:
                try:
                    result = await self._run_reme_job(
                        action,
                        needs_llm=action in _REME_LLM_ACTIONS,
                        raise_on_error=True,
                        lifecycle_locked=True,
                        **kwargs,
                    )
                except RuntimeError:
                    if action == "list_tags":
                        # The index can turn unhealthy between the pre-check
                        # and the job. Re-check health instead of matching the
                        # English exception text; unrelated failures stay on
                        # the generic path.
                        require_healthy_tag_index(reme)
                    raise
                if (
                    action == "list_tags"
                    and result is not None
                    and not getattr(result, "success", True)
                ):
                    # ReMe's BaseJob can return success=False with the tag
                    # index error in ``answer`` instead of raising it.
                    require_healthy_tag_index(reme)
                return result

        # Host-managed actions acquire the exclusive lifecycle lock and must
        # therefore run after releasing the ordinary ReMe job lease. The
        # caller already holds the maintenance guard.
        embedding = self._embedding_service()
        if action == "reindex":
            return await embedding.rebuild_index(
                str(kwargs.get("scope", "all")),
            )
        restored = await embedding.undo_reindex()
        return MemoryActionResponse(success=True, answer=restored)

    @asynccontextmanager
    async def _reindex_maintenance_guard(self) -> AsyncIterator[None]:
        """Serialize host maintenance before any await."""
        if getattr(self, "_reindex_active", False):
            raise MemoryReindexConflictError(
                "Memory index maintenance is already running",
            )
        self._reindex_active = True
        try:
            yield
        finally:
            self._reindex_active = False

    async def _rebuild_index(
        self,
        scope: str = "all",
    ) -> MemoryActionResult | None:
        """Execute the host-managed reindex implementation."""
        async with self._reindex_maintenance_guard():
            return await self._embedding_service().rebuild_index(scope)

    async def _undo_reindex(self) -> EmbeddingModelConfig:
        """Execute the host-managed embedding rollback implementation."""
        async with self._reindex_maintenance_guard():
            return await self._embedding_service().undo_reindex()

    async def _run_scheduled_action(self, action: str) -> None:
        """Run one configured action on behalf of the cron service."""
        kwargs: dict[str, Any]
        if action == "auto_dream":
            kwargs = {"date": "", "hint": ""}
        else:
            cfg = await run_sync_io(self._load_memory_config)
            if action == "daily_paper":
                kwargs = {
                    "date": "",
                    "force": False,
                    "use_hf_mirror": bool(
                        cfg.daily_paper_use_hf_mirror,
                    ),
                    "topics": str(cfg.daily_paper_topics or ""),
                }
            elif action == "auto_fin":
                kwargs = {
                    "date": "",
                    "topics": str(cfg.auto_fin_topics or ""),
                    "window_hours": float(cfg.auto_fin_window_hours),
                }
            else:
                raise ValueError(f"Unsupported scheduled action: {action}")

        response = await self.run_action(action, **kwargs)
        if response is None:
            raise RuntimeError(
                f"Memory action '{action}' is unavailable",
            )
        if not response.success:
            raise RuntimeError(str(response.answer))

    @property
    def is_reindexing(self) -> bool:
        """Whether an explicit index rebuild or rollback is active."""
        return bool(getattr(self, "_reindex_active", False))
