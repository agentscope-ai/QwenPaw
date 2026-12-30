# -*- coding: utf-8 -*-
"""Workspace: Encapsulates a complete independent agent runtime.

Each Workspace represents a standalone agent workspace with its own:
- ChannelManager (communication channels)
- BaseMemoryManager (conversation memory)
- DriverManager (external capability runtime, currently MCP)
- CronManager (scheduled tasks)
- WorkspacePlugins (tool/hook/command/prompt registries)

Request processing is handled by ``Runtime`` (see ``stream_query``).
"""

import asyncio
import logging
from contextlib import aclosing, nullcontext
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncGenerator,
    Callable,
    Iterable,
    Optional,
)

from ..._session_request import is_ephemeral_request
from ...config.timezone import normalize_tz
from ..._session_signals import TURN_COMMIT_KEY
from ...schemas import AgentRequest, AgentResponse, RunStatus
from ...tool_calls import CancelReason
from ...runtime import Runtime
from ...runtime.backends.session import (
    own_console_chat,
    resolve_chat_harness,
)
from ...checkpoints.runtime import RUNTIME as CHECKPOINT_RUNTIME
from ...config.utils import load_config
from ...constant import WORKING_DIR
from ...token_usage.turn_usage import (
    add_session_cache_usage,
    resolve_turn_usage,
)
from ...utils.io_utils import run_async_to_completion, run_sync_io

from .service_manager import ServiceDescriptor, ServiceManager
from .workspace_plugins import WorkspacePlugins
from .service_factories import (
    create_driver_service,
    create_chat_service,
    create_channel_service,
    create_agent_config_watcher,
    create_mail_monitor_service,
)
from .local_workspace import QwenPawLocalWorkspace
from ..visible_output import VisibleOutput
from ..sessions import SessionRegistry
from ..sessions.registry import RunUnavailableError
from ..sessions.runtime import current_run, foreground_tool_cancellation
from ..chats.harness_selection import require_usable, resolve_selection
from ..chats.session import DatabaseSession
from ..chats.transcript_catalog import TranscriptCatalog
from ..chats.history_store import TranscriptHistoryStore
from ..chats.transcript_recorder import (
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
    TranscriptRecorder,
)
from ..chats.utils import session_state_to_messages
from ..crons.manager import CronManager
from ..crons.repo.json_repo import JsonJobRepository
from ...config.config import (
    agent_backend_settings,
    load_agent_config,
    load_agent_config_async,
)
from ...utils.logging import sanitize_log_value
from ...plugins._events import observe_stream as _sdk_observe_stream

if TYPE_CHECKING:
    from ...memory import MemoryBackendContext
    from ..driver_connection import DriverConnection

logger = logging.getLogger(__name__)

_MEMORY_BACKEND_FALLBACK = "remelight"
_TURN_USAGE_SNAPSHOT_CONTEXT_KEY = "_qwenpaw_turn_usage_snapshot"


def _configured_memory_backend_id(ws: "Workspace") -> str:
    """Return the canonical backend selected in persisted Agent config."""
    return ws.config.running.memory_manager_backend.strip().lower()


def _effective_memory_backend_id(ws: "Workspace") -> str:
    """Resolve the runtime backend without rewriting the configured choice."""
    from ...memory import (
        MemoryBackendUnavailableError,
        get_memory_manager_backend,
    )

    configured = _configured_memory_backend_id(ws)
    try:
        get_memory_manager_backend(configured)
    except MemoryBackendUnavailableError:
        if configured == _MEMORY_BACKEND_FALLBACK:
            raise
        logger.warning(
            "Configured memory backend '%s' is unavailable for agent '%s'; "
            "using '%s' until the configured backend is available",
            sanitize_log_value(configured),
            sanitize_log_value(ws.agent_id),
            _MEMORY_BACKEND_FALLBACK,
        )
        return _MEMORY_BACKEND_FALLBACK
    return configured


def _memory_backend_context(
    ws: "Workspace",
    backend_id: str | None = None,
) -> "MemoryBackendContext":
    """Snapshot all construction settings used by core and plugin backends."""
    from ...memory import MemoryBackendContext

    config = ws.config
    running = config.running
    backend_id = backend_id or _configured_memory_backend_id(ws)
    backend_configs = getattr(running, "memory_backend_configs", {})
    raw_config = dict(backend_configs.get(backend_id, {}) or {})
    try:
        estimate_divisor = float(
            running.light_context_config.token_count_estimate_divisor,
        )
    except (AttributeError, TypeError, ValueError):
        estimate_divisor = 4.0
    return MemoryBackendContext(
        agent_id=ws.agent_id,
        working_dir=ws.workspace_dir,
        host_working_dir=WORKING_DIR,
        backend_config=raw_config,
        language=getattr(config, "language", "zh") or "zh",
        token_estimate_divisor=(
            estimate_divisor if estimate_divisor > 0 else 4.0
        ),
    )


def _memory_manager_reuse_compatible(
    workspace: "Workspace",
    instance: Any,
) -> bool:
    """Keep an unchanged memory service only when its backend can be reused.

    Reused services do not receive ``start()`` on workspace reload.  Remote
    backends therefore must be recreated when their endpoint, credentials,
    scope, timeout, or search settings change; otherwise the old HTTP client
    would continue serving the new workspace configuration. Language and
    token estimates are also frozen in the plugin's construction context.
    A backend can also decline reuse after a terminal initialization failure.
    """
    old_context = getattr(instance, "context", None)
    if old_context is None:
        return False
    if old_context != _memory_backend_context(
        workspace,
        _effective_memory_backend_id(workspace),
    ):
        return False
    return instance.can_reuse_on_reload()


class Workspace:  # pylint: disable=too-many-public-methods
    """Single agent workspace with complete runtime components.

    Each Workspace is an independent agent instance with its own:
    - ChannelManager: Manages communication channels
    - BaseMemoryManager: Manages conversation memory
    - DriverManager: Manages external capabilities exposed through Drivers
    - CronManager: Manages scheduled tasks
    - WorkspacePlugins: Per-workspace pluggable registries

    Request processing goes through ``stream_query`` which delegates
    to ``Runtime.run()``.
    """

    def __init__(
        self,
        agent_id: str,
        workspace_dir: str,
        *,
        mode_config_overrides: dict[str, dict[str, Any]] | None = None,
    ):
        """Initialize agent instance.

        Args:
            agent_id: Unique agent identifier
            workspace_dir: Path to agent's workspace directory
            mode_config_overrides: Process-local mode settings, never saved.
        """
        self.mode_config_overrides = {
            name: dict(values)
            for name, values in (mode_config_overrides or {}).items()
        }
        self.agent_id = agent_id
        self.driver_connections: dict[str, DriverConnection] = {}
        self.workspace_dir = Path(workspace_dir).expanduser()
        self.workspace_dir.mkdir(parents=True, exist_ok=True)

        # Per-workspace pluggable registries (tools, hooks, commands, prompts)
        self.plugins = WorkspacePlugins()
        self._local_workspace = QwenPawLocalWorkspace(
            tool_registry=self.plugins.tool_registry,
            workdir=str(self.workspace_dir),
            workspace_id=agent_id,
            default_mcps=[],
            skill_paths=[],
        )

        # Service manager (unified component management)
        self._service_manager = ServiceManager(self)

        # Non-service state
        self._config = None  # Loaded before start()
        self._config_mtime: float | None = None
        self.cron_start_paused = False
        self._started = False
        self._mcp_feature_lock = asyncio.Lock()
        self._start_attempted = False
        self._manager = None  # Reference to MultiAgentManager
        self._sessions = SessionRegistry()
        self.app_services: Any = None
        self._backend_runtime = None

        # Register all services
        self._register_services()

        logger.debug(
            f"Created Workspace: {sanitize_log_value(agent_id)} "
            f"at {self.workspace_dir}",
        )

    # Service access via properties (delegates to ServiceManager)
    @property
    def session(self) -> Optional[DatabaseSession]:
        """Get session instance from ServiceManager."""
        return self._service_manager.services.get("session")

    @property
    def memory_manager(self):
        """Get memory manager instance from ServiceManager."""
        return self._service_manager.services.get("memory_manager")

    @property
    def driver_manager(self):
        """Get DriverManager instance from ServiceManager."""
        return self._service_manager.services.get("driver_manager")

    @property
    def chat_manager(self):
        """Get chat manager instance from ServiceManager."""
        return self._service_manager.services.get("chat_manager")

    @property
    def transcript_store(self) -> Optional[TranscriptCatalog]:
        """Get the durable transcript store, when available."""
        return self._service_manager.services.get("transcript_store")

    @property
    def history_store(self) -> Optional[TranscriptHistoryStore]:
        """Get the storage-independent conversation history reader."""
        transcript = self.transcript_store
        if transcript is None:
            return None
        return TranscriptHistoryStore(transcript)

    @property
    def channel_manager(self):
        """Get channel manager instance from ServiceManager."""
        return self._service_manager.services.get("channel_manager")

    @property
    def cron_manager(self):
        """Get cron manager instance from ServiceManager."""
        return self._service_manager.services.get("cron_manager")

    @property
    def mail_monitor(self):
        """Get mail push monitor instance from ServiceManager."""
        return self._service_manager.services.get("mail_monitor")

    # Non-service state
    @property
    def sessions(self) -> SessionRegistry:
        """Get the execution owners and output streams for this agent."""
        return self._sessions

    async def deliver(self, envelope, native_request=None, context_grant=None):
        """Deliver authenticated input, optionally with a context-only grant."""
        from ..sessions.delivery import deliver

        return await deliver(self, envelope, native_request, context_grant)

    def set_sessions(self, sessions: SessionRegistry) -> None:
        """Retain existing sessions across a workspace replacement."""
        if self._started:
            raise RuntimeError(
                f"Cannot replace sessions for started workspace "
                f"'{self.agent_id}'",
            )
        self._sessions = sessions

    @property
    def config(self):
        """Agent configuration pinned to this workspace instance.

        ``load_agent_config`` hands out detached copies to protect its
        cache, but the ubiquitous write idiom -- mutate
        ``workspace.config`` in place, then
        ``save_agent_config(workspace.config)`` -- needs BOTH property
        accesses to observe the same object, or the save silently
        persists an unpatched fresh copy and the write is lost.  The
        snapshot is therefore pinned per workspace and refreshed only
        when agent.json's mtime moves (any save or external edit).
        """
        current_mtime = self._agent_config_file_mtime()
        if self._config is None or current_mtime != self._config_mtime:
            self._config = load_agent_config(self.agent_id)
            self._config_mtime = current_mtime
        return self._config

    def _agent_config_file_mtime(self) -> float | None:
        try:
            return (self.workspace_dir / "agent.json").stat().st_mtime
        except OSError:
            return None

    @property
    def local_workspace(self) -> QwenPawLocalWorkspace:
        """AgentScope LocalWorkspace routing tools to ToolRegistry."""
        return self._local_workspace

    @property
    def backend_runtime(self):
        """Create plugin backend execution for an actual operation."""
        if self._backend_runtime is None:
            from ...runtime.backends.execution import BackendExecution

            self._backend_runtime = BackendExecution(
                self.workspace_dir,
                self.session,
                self.agent_id,
                self,
            )
        return self._backend_runtime

    def bootstrap_plugins(  # pylint: disable=too-many-branches
        self,
        *,
        builtin_tool_funcs: Iterable[Any] | None = None,
        builtin_contributor_clses: Iterable[type] | None = None,
        builtin_mode_clses: Iterable[type] | None = None,
        builtin_hook_clses: Iterable[type] | None = None,
        builtin_command_specs: Iterable[Any] | None = None,
        builtin_fallback_handler: Any | None = None,
    ) -> None:
        """Populate per-workspace registries with built-in classes.

        Called once by ``WorkspaceRegistry`` immediately after creation.
        """
        if builtin_tool_funcs:
            tr = self.plugins.tool_registry
            for func in builtin_tool_funcs:
                try:
                    desc = getattr(func, "_tool_descriptor", None)
                    if desc is not None:
                        tr.register(desc)
                    else:
                        logger.debug(
                            "bootstrap: %s has no _tool_descriptor, skipped",
                            getattr(func, "__name__", func),
                        )
                except Exception:
                    logger.debug(
                        "bootstrap: tool register failed for %s",
                        getattr(func, "__name__", func),
                        exc_info=True,
                    )

        if builtin_contributor_clses:
            for cls in builtin_contributor_clses:
                try:
                    self.plugins.prompt_manager.register(cls())
                except Exception:
                    logger.debug(
                        "bootstrap: contributor register failed for %s",
                        cls,
                        exc_info=True,
                    )

        if builtin_hook_clses:
            for cls in builtin_hook_clses:
                try:
                    self.plugins.hook_registry.register(cls())
                except Exception:
                    logger.debug(
                        "bootstrap: hook register failed for %s",
                        cls,
                        exc_info=True,
                    )

        if builtin_command_specs:
            for spec in builtin_command_specs:
                try:
                    self.plugins.slash_command_registry.register(spec)
                except Exception:
                    logger.debug(
                        "bootstrap: command register failed for %s",
                        getattr(spec, "name", spec),
                        exc_info=True,
                    )

        if builtin_fallback_handler is not None:
            try:
                self.plugins.slash_command_registry.register_fallback(
                    builtin_fallback_handler,
                )
            except Exception:
                logger.debug(
                    "bootstrap: fallback handler register failed",
                    exc_info=True,
                )

        if builtin_mode_clses:
            for cls in builtin_mode_clses:
                try:
                    mode = cls()
                    self.plugins.register_mode(mode, self)
                except Exception:
                    logger.debug(
                        "bootstrap: mode register failed for %s",
                        cls,
                        exc_info=True,
                    )

        try:
            from ...modes.custom_loop import load_custom_loop_modes

            load_custom_loop_modes(self)
        except Exception:
            logger.warning(
                "bootstrap: custom loop modes could not be loaded",
                exc_info=True,
            )

        # pylint: disable=protected-access
        n_hooks = len(self.plugins.hook_registry._by_phase)
        n_cmds = len(
            self.plugins.slash_command_registry._by_name,
        )
        # pylint: enable=protected-access
        logger.info(
            "workspace %s: bootstrap_plugins complete "
            "(hooks=%d commands=%d modes=%d)",
            sanitize_log_value(self.agent_id),
            n_hooks,
            n_cmds,
            len(self.plugins.modes),
        )

    def set_manager(self, manager) -> None:
        """Set reference to MultiAgentManager for /daemon restart.

        Args:
            manager: MultiAgentManager instance
        """
        self._manager = manager

    def set_app_services(self, app_services: Any) -> None:
        """Inject the cross-workspace AppServiceManager reference."""
        self.app_services = app_services

    async def wait_execution_ready(self) -> None:
        manager = getattr(self, "_manager", None)
        available = getattr(manager, "assert_agent_available", None)
        if available is not None:
            available(self.agent_id)
        wait_ready = getattr(manager, "wait_workspace_ready", None)
        if wait_ready is not None:
            await wait_ready(self)

    async def chat_harness(self, config, chat):
        """Resolve explicit selection, legacy ownership, then the agent default."""
        return await resolve_chat_harness(
            config.backend,
            chat,
            self.transcript_store,
            getattr(self.session, "ensure_legacy_migrated", None),
        )

    async def harness_project(self, config, chat, harness=None):
        """Resolve the same primary project for submission and native forks.

        A Harness without handoff runs in the workspace, as it always did:
        its native sessions are found by the directory they started in.
        Named here, it stays there whatever project is chosen.
        """
        capabilities = harness and self.backend_runtime.approval_capabilities(
            harness,
        )
        if capabilities and not capabilities.session_handoff:
            return self.workspace_dir
        # A chat that no user opened in the Console runs in the workspace,
        # as it always did.
        if chat is not None and not own_console_chat(chat):
            return self.workspace_dir
        from ...services.project_directory import (
            agent_project_dirs_from_config,
            resolve_effective_project_dirs,
            session_project_dirs_raw_from_meta,
        )

        dirs = await run_sync_io(
            resolve_effective_project_dirs,
            self.workspace_dir,
            agent_project_dirs=agent_project_dirs_from_config(config),
            session_project_dirs=session_project_dirs_raw_from_meta(
                chat.meta if chat else None,
            ),
        )
        if not dirs.primary.exists:
            raise ValueError(
                f"Project directory unavailable: {dirs.primary_path}",
            )
        return dirs.primary_path

    async def stream_query(
        self,
        request: Any,
    ) -> AsyncGenerator[Any, None]:
        """Process a request through the Runtime pipeline.

        Drop-in replacement for the old ``Runner.stream_query()``.
        """
        await self.wait_execution_ready()

        request = Runtime.normalize_request(request)
        if (
            isinstance(request, AgentRequest)
            and not request._channel_control
            and current_run.get() is None
        ):
            stream = self.sessions.stream_direct(
                self,
                request,
                self._stream_as_writer,
                self.wait_execution_ready,
                foreground_tool_cancellation(
                    getattr(self, "app_services", None),
                    self,
                    request.session_id,
                ),
            )
        else:
            stream = self._stream_as_writer(request)
        async with aclosing(stream):
            async for event in stream:
                yield event

    async def _stream_as_writer(self, request):
        session_id = str(getattr(request, "session_id", "") or "")
        identity = (
            session_id,
            str(getattr(request, "user_id", "") or session_id),
            str(getattr(request, "channel", "") or ""),
        )

        run = current_run.get()
        owner = None
        if isinstance(request, AgentRequest):
            # Session-owned adapters either pass the original request or
            # build it in their stream (app tasks and cron).
            owner = (
                run
                if run is not None
                and not request._channel_control
                and (
                    run.request.payload is request
                    or run.request.payload is None
                )
                else None
            )
            request._run_id = owner.run_id if owner else None
            request._background_tool_results = (
                owner.background_results if owner else None
            )
        token = current_run.set(None)
        try:
            writer = (
                self.sessions.state_writer(identity)
                if isinstance(request, AgentRequest)
                and not request._channel_control
                else nullcontext()
            )
            with self.sessions.session_execution(self) as bind:
                bind(identity)
                if self.transcript_store is not None and await run_sync_io(
                    self.transcript_store.has_pending_session_deletion,
                    *identity,
                ):
                    raise RunUnavailableError(
                        "conversation deletion is pending",
                    )
                async with writer, aclosing(
                    self._stream_query(request),
                ) as stream:
                    async for event in stream:
                        if owner is not None:
                            owner.observe_response(event)
                        yield event
        finally:
            if isinstance(request, AgentRequest):
                request._run_id = None
                request._background_tool_results = None
            current_run.reset(token)

    @_sdk_observe_stream
    async def _stream_query(self, request: Any) -> AsyncGenerator[Any, None]:
        config = await load_agent_config_async(self.agent_id)
        request_context = dict(getattr(request, "request_context", None) or {})
        persistent_console = not is_ephemeral_request(request) and (
            getattr(request, "channel", None) == "console"
        )
        chat = None
        if persistent_console and self.chat_manager:
            chat_id = await self.chat_manager.get_chat_id_by_session(
                request.session_id,
                request.channel,
                request.user_id or request.session_id,
            )
            if chat_id:
                chat = await self.chat_manager.get_chat(chat_id)
        # Only a chat a user opened in the Console chooses how it runs.
        if not own_console_chat(chat):
            chat = None
        # A message that waited in a queue is not held to what its page
        # showed. It runs as the chat is set by now, and what it names of
        # the chat is only what it was written for.
        follows = (
            bool(chat)
            and request_context.get("follows_chat_selection") is True
            # A turn the host runs keeps what the host set for it.
            and not getattr(request, "_host_approval", False)
        )
        written = request_context.get("expected_approval")
        expected = request_context.get("expected_session_backend")
        backend, approval = await resolve_selection(
            self,
            chat,
            config=config,
            expected=None if follows else expected,
            expected_approval=None if follows else written,
        )
        require_usable(approval)
        moved = expected is not None and expected != backend
        chat_settings = {}
        resumes = False
        if chat:
            chat_settings = (chat.meta or {}).get("runtime_context") or {}
        if follows and (
            moved
            or backend == "qwenpaw"
            and not approval
            and written not in (None, "inherited")
        ):
            # What it names for another Harness, or for a permission the
            # chat has cleared since, says nothing to this run: the Agent's
            # applies where the chat saved none.
            request_context.pop("approval_level", None)
            request_context.pop("backend_controls", None)
            request.request_context = request_context
        if backend != "qwenpaw":
            if request_context.get("source") == "portability_adaptation":
                raise PermissionError(
                    "PawPort compatibility workers require the qwenpaw "
                    "backend",
                )
            settings = agent_backend_settings(config, backend)
            saved = (chat_settings.get("harness_settings") or {}).get(
                backend,
                {},
            )
            # The Agent's level may not exist on the model this chat selected.
            if saved.get("model") not in (None, settings.get("model")):
                settings.pop("reasoning_effort", None)
            for key in ("model", "reasoning_effort"):
                if saved.get(key):
                    settings[key] = saved[key]
            controls = request_context.get("backend_controls")
            if approval:
                settings.update(approval.settings)
            # What a run names, be it only a model, applies over that. Where
            # the chat's permission decides, only a turn the host runs does.
            if (
                controls
                and isinstance(controls, dict)
                and (not approval or getattr(request, "_host_approval", False))
            ):
                settings.update(controls)
            # /new and /clear leave the thread: they need neither its
            # project nor a check of it. A session without such a chat has
            # neither.
            resumes = bool(chat) and not self.backend_runtime.leaves_thread(
                block
                for message in request.input or []
                for block in message.content or []
            )
            cwd = (
                await self.harness_project(config, chat, backend)
                if resumes
                else self.workspace_dir
            )
            stream = self.backend_runtime.stream(
                backend,
                request,
                settings,
                cwd=cwd,
            )
        else:
            # A stale page or queued request cannot override the chat. A turn
            # nobody watches keeps the level the host set.
            if approval and not getattr(request, "_host_approval", False):
                level = approval.key
                if level == "JEV":
                    from ...services.session_thinking import (
                        decision_model_configured,
                    )

                    if not await run_sync_io(
                        decision_model_configured,
                        config,
                        backend,
                    ):
                        level = "STRICT"
                request.request_context = {
                    **request_context,
                    "approval_level": level,
                }
            rt = Runtime(
                workspace=self,
                app_services=self.app_services,
                project_harness_history=bool(chat and self.transcript_store),
            )
            stream = rt.run(request)
        # ACP uses the empty channel to keep its existing storage partition.
        request_channel = str(getattr(request, "channel", "") or "")
        transcript_store = (
            None if is_ephemeral_request(request) else self.transcript_store
        )
        legacy_messages = []
        if (
            transcript_store is not None
            and self.session is not None
            and getattr(request, "session_id", None)
        ):
            identity = {
                "session_id": str(getattr(request, "session_id", "") or ""),
                "user_id": str(
                    getattr(request, "user_id", "") or request.session_id,
                ),
                "channel": request_channel,
            }
            try:
                if await asyncio.to_thread(
                    transcript_store.has_incomplete_legacy_migration,
                    **identity,
                ):
                    await self.session.ensure_legacy_migrated(**identity)
                    if await asyncio.to_thread(
                        transcript_store.has_incomplete_legacy_migration,
                        **identity,
                    ):
                        raise RuntimeError("Legacy migration is incomplete")
                has_transcript = await asyncio.to_thread(
                    transcript_store.has_session,
                    **identity,
                )
                if not has_transcript:
                    state = await self.session.get_session_state_dict(
                        identity["session_id"],
                        identity["user_id"],
                        identity["channel"],
                    )
                    legacy_messages = await asyncio.to_thread(
                        session_state_to_messages,
                        state,
                    )
                    del state
            except Exception:
                logger.warning(
                    "Legacy transcript migration skipped for session %s",
                    sanitize_log_value(identity["session_id"]),
                    exc_info=True,
                )
                raise
            if resumes:
                await self.backend_runtime.resume_binding(
                    backend,
                    identity,
                    cwd=cwd,
                    allow_legacy=True,
                )
        recorder = TranscriptRecorder(
            store=transcript_store,
            request=request,
            legacy_messages=legacy_messages,
            harness=backend if chat else None,
        )
        del legacy_messages
        inbox = None
        failure = None
        lease = None
        lease_entered = False
        cancelled_errors = (
            asyncio.CancelledError,
            GeneratorExit,
            KeyboardInterrupt,
        )

        def acquire_lease() -> None:
            nonlocal lease_entered
            lease.__enter__()
            lease_entered = True

        async def settle() -> None:
            nonlocal failure
            if inbox is not None:
                # Stop admission without waiting on an in-flight commit.
                inbox.closed = True
            try:
                await stream.aclose()
            except BaseException as exc:
                if not recorder.finished and (
                    failure is None or isinstance(failure, cancelled_errors)
                ):
                    failure = exc
                else:
                    logger.warning("Stream cleanup failed", exc_info=True)
            if inbox is not None:
                await inbox.close()
            try:
                if failure is None:
                    await recorder.finish("completed")
                elif isinstance(failure, cancelled_errors):
                    await recorder.finish("cancelled")
            except BaseException as exc:
                if failure is None or isinstance(failure, cancelled_errors):
                    failure = exc
                else:
                    logger.warning("Turn settlement failed", exc_info=True)
            if failure is not None and not isinstance(
                failure,
                cancelled_errors,
            ):
                try:
                    await recorder.finish_failed(
                        {"code": type(failure).__name__, "message": ""},
                    )
                except BaseException:
                    logger.warning("Failure settlement failed", exc_info=True)

        try:
            if transcript_store is not None:
                lease = transcript_store.recording_lease(
                    session_id=recorder._session_id,
                    user_id=recorder._user_id,
                    channel=recorder._channel,
                    turn_id=recorder.turn_id,
                )
                await run_sync_io(acquire_lease)
            await recorder.start()
            if backend == "qwenpaw" and recorder.ready:
                inbox = getattr(request, "_run_inbox", None)
                if chat:
                    await run_sync_io(
                        transcript_store.record_delivery,
                        session_id=recorder._session_id,
                        user_id=recorder._user_id,
                        channel=request_channel,
                        turn_id=recorder.turn_id,
                        phase="dispatch",
                        data={"harness": backend},
                    )
            if inbox is not None:
                inbox.recorder = recorder
            output = VisibleOutput()
            async for item in stream:
                terminal = isinstance(item, AgentResponse) and item.status in (
                    RunStatus.Completed,
                    RunStatus.Cancelled,
                    RunStatus.Failed,
                )
                try:
                    if terminal:
                        await self.finalize_turn_usage(request)
                    await recorder.observe(item)
                except Exception:
                    # A failed final commit must not publish its staged state
                    # through either the error path or channel usage cleanup.
                    pending = request.request_context.get(TURN_COMMIT_KEY, {})
                    post_response = pending.pop("post_response", None)
                    pending.clear()
                    if post_response is not None:
                        try:
                            await post_response(False)
                        except Exception:
                            logger.exception("Post-save failure hook failed")
                    request.request_context[
                        _TURN_USAGE_SNAPSHOT_CONTEXT_KEY
                    ] = {
                        "resolved": True,
                        "usage": None,
                        "context_usage": None,
                    }
                    raise
                if terminal:
                    pending = request.request_context.get(TURN_COMMIT_KEY, {})
                    post_response = pending.pop("post_response", None)
                    if post_response is not None:
                        await post_response("runtime" in pending)
                    pending = request.request_context.pop(TURN_COMMIT_KEY, {})
                    checkpoint = pending.get("checkpoint")
                    if checkpoint is not None:
                        try:
                            await CHECKPOINT_RUNTIME.schedule_auto_snapshot(
                                self,
                                **checkpoint,
                            )
                        except Exception:
                            logger.exception(
                                "Auto checkpoint scheduling failed",
                            )
                # Record the original before exposing display text to any reader.
                for visible in output.events(item):
                    yield visible
        except BaseException as exc:
            failure = exc
        finally:
            try:
                await run_async_to_completion(settle())
            except asyncio.CancelledError as exc:
                if failure is None or isinstance(failure, cancelled_errors):
                    failure = exc
            finally:
                if lease_entered:
                    try:
                        await run_async_to_completion(
                            run_sync_io(lease.__exit__, None, None, None),
                        )
                    except asyncio.CancelledError as exc:
                        if failure is None or isinstance(
                            failure,
                            cancelled_errors,
                        ):
                            failure = exc
        if failure is not None:
            raise failure

    async def finalize_turn_usage(
        self,
        request: Any,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Resolve and persist one turn's usage across durable stores."""
        if is_ephemeral_request(request):
            return None, None
        request_context = getattr(request, "request_context", None)
        if not isinstance(request_context, dict):
            request_context = {}
            request.request_context = request_context

        cached = request_context.get(_TURN_USAGE_SNAPSHOT_CONTEXT_KEY)
        if isinstance(cached, dict) and cached.get("resolved") is True:
            return cached.get("usage"), cached.get("context_usage")

        session_id = str(getattr(request, "session_id", "") or "")
        user_id = str(getattr(request, "user_id", "") or session_id)
        channel = str(getattr(request, "channel", "") or "")
        is_command = bool(request_context.get(f"conversation_command"))
        pending = request_context.get(TURN_COMMIT_KEY)
        runtime_state = (
            (pending.get("runtime") or {}).get("state")
            if pending is not None
            else None
        )
        turn, context_usage, _agent_state = await resolve_turn_usage(
            session_id=session_id,
            agent_id=self.agent_id,
            session=self.session,
            user_id=user_id,
            channel=channel,
            estimate_missing_usage=not is_command,
            **({"runtime_state": runtime_state} if runtime_state else {}),
        )
        session = self.session
        previous_usage = None
        if session is not None and (turn is not None or is_command):
            _, previous = await session.get_current_usage(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            previous_usage = (previous or {}).get(f"usage")
            if isinstance(previous_usage, dict) and turn is not None:
                turn = add_session_cache_usage(
                    turn,
                    None,
                    previous_usage=previous_usage,
                )
        request_context[_TURN_USAGE_SNAPSHOT_CONTEXT_KEY] = {
            "resolved": True,
            "usage": turn,
            "context_usage": context_usage,
        }
        if turn is None and context_usage is None:
            return None, None

        if pending is not None:
            pending["usage"] = {
                "usage": (
                    previous_usage if is_command and turn is None else turn
                ),
                "context_usage": context_usage,
            }
            return turn, context_usage

        session = self.session
        if session is not None:
            try:
                await session.set_current_usage(
                    session_id=session_id,
                    user_id=user_id,
                    channel=channel,
                    usage=(
                        previous_usage if is_command and turn is None else turn
                    ),
                    context_usage=context_usage,
                )
            except Exception:
                logger.warning(
                    "Current context usage persist skipped for session %s",
                    sanitize_log_value(session_id),
                    exc_info=True,
                )
                raise

        store = self.transcript_store
        transcript_turn_id = request_context.get(
            TRANSCRIPT_TURN_ID_CONTEXT_KEY,
        )
        if store is not None and transcript_turn_id:
            try:
                attached = await asyncio.to_thread(
                    store.attach_turn_usage,
                    session_id=session_id,
                    user_id=user_id,
                    channel=channel,
                    turn_id=str(transcript_turn_id),
                    usage=turn,
                    context_usage=context_usage,
                )
                if not attached:
                    logger.warning(
                        "Transcript turn usage target missing for session %s",
                        sanitize_log_value(session_id),
                    )
            except Exception:
                logger.warning(
                    "Transcript turn usage persist skipped for session %s",
                    sanitize_log_value(session_id),
                    exc_info=True,
                )
                raise

        return turn, context_usage

    def _register_services(  # pylint: disable=too-many-statements
        self,
    ) -> None:
        """Register all workspace services with ServiceManager.

        Uses declarative ServiceDescriptor configuration to replace
        hardcoded initialization logic.
        """
        # pylint: disable=protected-access
        from ...agents.memory.base_memory_manager import (
            MemoryBackendUnavailableError,
            create_memory_manager_backend,
            get_memory_manager_backend,
        )

        sm = self._service_manager

        def _memory_manager_class(ws: "Workspace") -> type:
            return get_memory_manager_backend(_effective_memory_backend_id(ws))

        def _create_memory_manager(ws: "Workspace") -> Any:
            configured = _configured_memory_backend_id(ws)
            try:
                return create_memory_manager_backend(
                    configured,
                    _memory_backend_context(ws, configured),
                )
            except MemoryBackendUnavailableError:
                if configured == _MEMORY_BACKEND_FALLBACK:
                    raise
                fallback = _effective_memory_backend_id(ws)
                return create_memory_manager_backend(
                    fallback,
                    _memory_backend_context(ws, fallback),
                )

        # Priority 5: LocalWorkspace (tool routing)
        def _init_local_workspace(
            ws: "Workspace",
            _service: Any,
            _publish: Callable[[Any], None],
        ) -> "QwenPawLocalWorkspace":
            return ws._local_workspace  # pylint: disable=protected-access

        sm.register(
            ServiceDescriptor(
                name="local_workspace",
                service_class=None,
                post_init=_init_local_workspace,
                start_method="initialize",
                stop_method="close",
                priority=5,
                concurrent_init=False,
            ),
        )

        # Runtime snapshots and display transcripts share one per-session DB.
        sm.register(
            ServiceDescriptor(
                name="transcript_store",
                service_class=TranscriptCatalog,
                init_args=lambda ws: {
                    "workspace_dir": ws.workspace_dir,
                    "recover_on_open": False,
                },
                start_method="recover_startup_state",
                stop_method="close",
                reusable=True,
                priority=10,
                concurrent_init=False,
            ),
        )

        sm.register(
            ServiceDescriptor(
                name="session",
                service_class=DatabaseSession,
                init_args=lambda ws: {
                    "catalog": ws.transcript_store,
                    "backend_runtime": lambda: ws.backend_runtime,
                    "legacy_save_dir": str(ws.workspace_dir / "sessions"),
                    "history_db_filename": (
                        ws.config.running.light_context_config.scroll_config.db_filename
                    ),
                },
                dependencies=["transcript_store"],
                priority=15,
                concurrent_init=False,
            ),
        )

        # Priority 20: Core services (concurrent)
        sm.register(
            ServiceDescriptor(
                name="memory_manager",
                service_class=_memory_manager_class,
                create_service=_create_memory_manager,
                start_method="start",
                stop_method="close",
                reusable=True,
                reuse_compatibility=_memory_manager_reuse_compatible,
                require_clean_stop=True,
                priority=20,
                concurrent_init=True,
                # reme depends on `agentscope.token`, which agentscope no
                # longer ships; let the workspace boot without
                # memory_manager when its import fails.
                optional=True,
                # The configured backend falls back before construction. A
                # missing core fallback remains a fatal installation error.
                fatal_exceptions=(MemoryBackendUnavailableError,),
            ),
        )

        sm.register(
            ServiceDescriptor(
                name="driver_manager",
                service_class=None,
                post_init=create_driver_service,
                stop_method="shutdown_all",
                require_clean_stop=True,
                priority=20,
                concurrent_init=True,
                optional=True,
            ),
        )

        sm.register(
            ServiceDescriptor(
                name="chat_manager",
                service_class=None,
                post_init=create_chat_service,
                reusable=True,
                priority=20,
                concurrent_init=True,
            ),
        )

        # Priority 30: Channel manager
        sm.register(
            ServiceDescriptor(
                name="channel_manager",
                service_class=None,
                post_init=create_channel_service,
                start_method="start_all",
                stop_method="stop_all",
                require_clean_stop=True,
                priority=30,
                concurrent_init=False,
            ),
        )

        # Priority 40: Cron manager
        sm.register(
            ServiceDescriptor(
                name="cron_manager",
                service_class=CronManager,
                init_args=lambda ws: {
                    "repo": JsonJobRepository(
                        str(ws.workspace_dir / "jobs.json"),
                    ),
                    "workspace": ws,
                    "channel_manager": ws._service_manager.services.get(
                        "channel_manager",
                    ),
                    "timezone": normalize_tz(
                        load_config().user_timezone or "UTC",
                    )
                    or "UTC",
                    "agent_id": ws.agent_id,
                    "start_paused": ws.cron_start_paused,
                },
                start_method="start",
                stop_method="stop",
                priority=40,
                concurrent_init=False,
            ),
        )

        # Priority 45: Mail push monitor (conditional: mail.push enabled)
        sm.register(
            ServiceDescriptor(
                name="mail_monitor",
                service_class=None,
                post_init=create_mail_monitor_service,
                start_method="start",
                stop_method="stop",
                priority=45,
                concurrent_init=False,
                require_clean_stop=True,
            ),
        )

        # Priority 50: Agent Config Watcher (conditional)
        sm.register(
            ServiceDescriptor(
                name="agent_config_watcher",
                service_class=None,
                post_init=create_agent_config_watcher,
                start_method="start",
                stop_method="stop",
                priority=50,
                concurrent_init=False,
            ),
        )

    async def set_reusable_components(self, components: dict) -> None:
        """Set components to reuse from previous instance.

        Must be called BEFORE start(). Allows reusing components that support
        hot-reload without recreating them. If a service has a reload_func,
        it will be called during this process.

        Args:
            components: Dict mapping component name to instance.
                Supported keys:
                - 'memory_manager': BaseMemoryManager instance
                - 'chat_manager': ChatManager instance

        Example:
            new_ws = Workspace("default", workspace_dir)
            await new_ws.set_reusable_components({
                'memory_manager': old_ws.memory_manager,
                'chat_manager': old_ws.chat_manager,
            })
            await new_ws.start()
        """
        if self._started:
            logger.warning(
                f"Cannot set reusable components for already started "
                f"workspace: {sanitize_log_value(self.agent_id)}",
            )
            return

        # Delegate to ServiceManager
        for name, component in components.items():
            await self._service_manager.set_reusable(name, component)

    async def sync_mcp_features(self, available: bool) -> None:
        """Align Mail/ACP producers with protocol availability in this instance."""
        async with self._mcp_feature_lock:
            if not available:
                if self.mail_monitor is not None:
                    await self.mail_monitor.stop()
                from ...agents.acp.service import get_acp_service
                from ..mcp.feature_gate import is_mcp_ready

                service = get_acp_service(self.agent_id)
                if service is not None:
                    # ACP is agent-scoped: retiring this instance alone must
                    # not clear sessions used by its successor.
                    await service.close_all_sessions(
                        only_if=lambda: get_acp_service(self.agent_id)
                        is service
                        and not is_mcp_ready(workspace_id=self.agent_id),
                    )
            elif self._started:
                from ...plugins.registry import PluginRegistry
                from ...plugins._drivers import workspace_is_current

                registry = PluginRegistry()
                if not workspace_is_current(
                    registry,
                    self,
                ) or not registry.projector.start_allowed(
                    "driver_protocol",
                    "mcp",
                    "qwenpaw-mcp",
                    self,
                ):
                    return
                if self.mail_monitor is not None:
                    await self.mail_monitor.start()
                else:
                    descriptor = self._service_manager.descriptors[
                        "mail_monitor"
                    ]
                    await self._service_manager._start_service(descriptor)

    async def start(self):
        """Start workspace and initialize all components."""
        if self._started:
            logger.debug(
                "Workspace already started: "
                f"{sanitize_log_value(self.agent_id)}",
            )
            return

        self._start_attempted = True
        from ...plugins.registry import PluginRegistry

        PluginRegistry().projector.track_workspace(self)

        logger.info(
            f"Starting workspace: {sanitize_log_value(self.agent_id)}",
        )

        from ...agents.skill_system import (
            ensure_skill_pool_initialized,
        )

        try:
            ensure_skill_pool_initialized()
        except Exception as e:
            logger.warning(
                "Skill pool initialization failed (non-fatal): "
                f"{sanitize_log_value(e)}",
            )

        try:
            # 1. Load agent configuration
            self._config = load_agent_config(self.agent_id)
            logger.debug(
                "Loaded config for agent: "
                f"{sanitize_log_value(self.agent_id)}",
            )

            # 2. Run legacy weixin -> wechat data migrations BEFORE services
            # start so ChatManager / Runner see the canonical layout.
            self._migrate_legacy_weixin_data()

            # 3. Start all services via ServiceManager
            await self._service_manager.start_all()

            from ..chats.api import (
                recover_pending_deletions,
                recover_pending_forks,
            )

            try:
                await recover_pending_deletions(self)
            except Exception:
                logger.exception("Pending conversation cleanup failed")
            try:
                await recover_pending_forks(self)
            except Exception:
                logger.exception("Pending native fork recovery failed")

            self._started = True
            logger.info(
                "Workspace started successfully: "
                f"{sanitize_log_value(self.agent_id)}",
            )

        except BaseException as error:
            if not isinstance(error, asyncio.CancelledError):
                logger.error(
                    "Failed to start agent instance "
                    f"{sanitize_log_value(self.agent_id)}: "
                    f"{sanitize_log_value(error)}",
                )
            # Clean up partially started components
            try:
                await run_async_to_completion(
                    self.stop(final=True, preserve_reused=True),
                )
            except asyncio.CancelledError:
                # A later cancellation request was delayed until cleanup
                # completed. Preserve the original startup cancellation.
                if not isinstance(error, asyncio.CancelledError):
                    raise
            except BaseException as cleanup_error:
                logger.warning(
                    "Failed to clean up partially started workspace "
                    f"{sanitize_log_value(self.agent_id)}: "
                    f"{sanitize_log_value(cleanup_error)}",
                )
            raise

    def _migrate_legacy_weixin_data(self) -> None:
        """Eagerly migrate legacy weixin -> wechat data on workspace start.

        Each step is guarded so a failure logs a warning instead of
        blocking startup; affected files stay in their legacy state.
        """
        from ..crons.repo.json_repo import (
            migrate_final_mode_to_stream,
            migrate_legacy_weixin_jobs_file,
        )
        from ..chats.repo.json_repo import migrate_legacy_weixin_chats_file
        from ..chats.session import migrate_legacy_weixin_session_files

        try:
            migrate_legacy_weixin_chats_file(
                self.workspace_dir / "chats.json",
            )
        except Exception as exc:
            logger.warning(
                "weixin->wechat chats.json migration failed for "
                "agent %s: %s",
                sanitize_log_value(self.agent_id),
                sanitize_log_value(exc),
            )

        try:
            migrate_legacy_weixin_jobs_file(
                self.workspace_dir / "jobs.json",
            )
        except Exception as exc:
            logger.warning(
                "weixin->wechat jobs.json migration failed for "
                "agent %s: %s",
                sanitize_log_value(self.agent_id),
                sanitize_log_value(exc),
            )

        try:
            migrate_legacy_weixin_session_files(
                str(self.workspace_dir / "sessions"),
            )
        except Exception as exc:
            logger.warning(
                "weixin->wechat sessions migration failed for agent %s: %s",
                sanitize_log_value(self.agent_id),
                sanitize_log_value(exc),
            )

        try:
            migrate_final_mode_to_stream(
                self.workspace_dir / "jobs.json",
            )
        except Exception as exc:
            logger.warning(
                "final->stream jobs.json migration failed for agent %s: %s",
                sanitize_log_value(self.agent_id),
                sanitize_log_value(exc),
            )

    async def cancel_active_requests(self) -> None:
        """Cancel this workspace's runs and close any queue it still owns."""
        await self.sessions.stop_owned_runs(self, CancelReason.SHUTDOWN)
        manager = self._manager
        if manager is None or manager.get_loaded_agent(self.agent_id) is self:
            self.sessions.discard_retained_work()

    async def stop(
        self,
        final: bool = True,
        preserve_reused: bool = False,
    ):
        """Stop agent instance and clean up all resources.

        Attempt every independent cleanup stage before reporting errors.
        Failed cleanup retains running flags and unfinished handles for retry.

        Args:
            final: If True (default), stop ALL services including reusable.
                   If False, skip reusable services (for reload scenario).
            preserve_reused: Keep services borrowed from another workspace
                alive while cleaning up this workspace.
        """
        if not self._started and not self._start_attempted:
            logger.debug(
                f"Workspace not started: {sanitize_log_value(self.agent_id)}",
            )
            return

        logger.info(
            "Stopping agent instance: "
            f"{sanitize_log_value(self.agent_id)} (final={final})",
        )

        from ...agents.memory.proactive.proactive_trigger import (
            stop_workspace_monitors,
        )

        await stop_workspace_monitors(self)
        if final:
            # Keep services available until request persistence and cleanup
            # complete. Reloads drain naturally and must not cancel requests.
            await self.cancel_active_requests()
        else:
            self.sessions.discard_owned_notices(self)

        # Revoke this instance's plugin bindings while its managers are alive.
        # Reload candidates and draining old instances may share an agent id.
        from ...plugins.registry import PluginRegistry

        if self.channel_manager is not None:
            from ...plugins.lifecycle import QuiescenceError

            if not await self.channel_manager.quiesce(for_stop=True):
                raise QuiescenceError("CHANNEL_DRAIN_TIMEOUT")
        errors: list[tuple[str, Exception]] = []
        try:
            await PluginRegistry().projector.revoke_workspace(self)
        except Exception as exc:
            errors.append(("plugin bindings", exc))
        if self.channel_manager is not None:
            try:
                await self.channel_manager.stop_all()
            except Exception as exc:
                errors.append(("channels", exc))

        # Stop all services via ServiceManager (handles reuse automatically)
        try:
            await self._service_manager.stop_all(
                final=final,
                preserve_reused=preserve_reused,
            )
        except Exception as exc:
            errors.append(("services", exc))

        if self._backend_runtime is not None:
            try:
                await self._backend_runtime.close()
            except Exception as exc:
                errors.append(("plugin backends", exc))
            else:
                self._backend_runtime = None

        if len(errors) == 1:
            raise errors[0][1]
        if errors:
            details = "; ".join(f"{stage}: {exc}" for stage, exc in errors)
            raise RuntimeError(f"Workspace cleanup failed: {details}") from (
                errors[0][1]
            )

        self._started = False
        self._start_attempted = False
        PluginRegistry().projector.forget_workspace(self)
        logger.info(
            f"Workspace stopped: {sanitize_log_value(self.agent_id)}",
        )

    def __repr__(self) -> str:
        """String representation of workspace."""
        status = "started" if self._started else "stopped"
        return (
            f"Workspace(id={self.agent_id}, "
            f"workspace={self.workspace_dir}, "
            f"status={status})"
        )
