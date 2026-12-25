# -*- coding: utf-8 -*-
"""Agent command handler for system commands.

This module handles system commands like /compact, /new, /clear, etc.
"""

import asyncio
import json
import logging
import shlex
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentscope.message import HintBlock, Msg, TextBlock
from reme.config import parse_action, parse_kwargs

from .._session_request import is_ephemeral_request
from ..config.config import get_model_max_input_length, load_agent_config
from ..app.chats.transcript_catalog import resolve_session_database_path
from ..constant import DEBUG_HISTORY_FILE, MAX_LOAD_HISTORY_COUNT
from ..exceptions import SystemCommandException
from ..loop.gates.runner import clear_pending_gate_state
from ..providers.model_selection import request_model_override
from ..services.session_thinking import apply_session_thinking
from ..utils.io_utils import run_sync_io
from .context.scroll.continuation_summary import (
    ContinuationSummary,
    redact_secrets,
)
from .memory.action_provider import MemoryActionProvider, MemoryActionSpec
from .middlewares import (
    discard_auto_memory_turns,
    manual_compact_memory_by_handler,
    reset_auto_memory_turn_state,
)
from .utils.context_stats import format_history_str

if TYPE_CHECKING:
    from agentscope.agent import Agent
    from agentscope.state import AgentState

    from .memory import BaseMemoryManager

logger = logging.getLogger(__name__)

# User-facing conversation commands and their summaries, used when
# advertising commands to clients (e.g. the ACP
# ``available_commands_update`` notification). Intentionally a small,
# curated subset of ``SYSTEM_COMMANDS`` — only the conversation commands
# meant to be typed by users are advertised (``/clear``, ``/compact``,
# ``/reme``).
# The rest are still handled if typed but are not advertised, to keep the
# ACP command palette focused:
#   - ``new`` overlaps the dedicated ACP ``new_session`` affordance (clients
#     start a fresh session natively); ``/clear`` covers the in-session
#     "start over" need, so ``/new`` is not advertised over ACP.
#   - ``history``, ``plan``, ``compact_str``, ``auto_memory_status``,
#     ``message``, ``dump_history``, ``load_history``, ``proactive`` are
#     internal/programmatic.
# Descriptions mirror the console command palette copy
# (``console/src/locales/en.json`` → ``chat.commands``) where they overlap,
# so the same wording is shown across the web UI and ACP clients.
SYSTEM_COMMAND_DESCRIPTIONS: dict[str, str] = {
    "clear": "Clear the conversation context",
    "compact": (
        "Compact the conversation context; optional instruction supported"
    ),
    "reme": "Run and inspect ReMe memory actions",
}
# Manual ``/compact`` skips the auto ``trigger_ratio`` gate and runs compaction
# directly; the field is constrained ``gt=0``, so we use a negligible value
# rather than zero.
_FORCE_TRIGGER_RATIO = 1e-6
_MAX_COMPACT_HINT_CHARS = 2000
_MAX_REME_OUTPUT_CHARS = 20000
_MAX_REME_METADATA_CHARS = 8000
_REME_TRUNCATION_SUFFIX = "\n\n… ReMe output truncated by QwenPaw."
# ``enable_serve`` describes ReMe's backend/API surface; it is not a chat
# authorization decision.  Keep the slash-command surface deliberately narrow
# so raw vault operations and global maintenance actions cannot bypass normal
# tool approvals.
# Chat-safe actions are intentionally named here rather than inferred from job
# schemas.  High-level memory workflows may update their own managed data, but
# callers cannot choose arbitrary vault paths or trigger global index changes.
_REME_CHAT_SAFE_ACTIONS = frozenset(
    {
        "status",
        "search",
        "list_tags",
        "proactive",
        "auto_memory",
        "auto_dream",
        "daily_paper",
        "auto_fin",
    },
)
# These actions remain available from chat, but unlike read-only inspection
# they can consume external/LLM resources and persist results.  The runtime
# adapter therefore requires an explicit approval before dispatching them.
_REME_APPROVAL_REQUIRED_ACTIONS = frozenset(
    {"auto_dream", "daily_paper", "auto_fin"},
)

ReMeActionAuthorizer = Callable[
    [str, dict[str, Any]],
    Awaitable[bool],
]


def _fmt_tokens(n: int) -> str:
    """Format token count as e.g. '82.3k' or '450'."""
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


class ConversationCommandHandlerMixin:
    """Mixin for conversation (system) commands: /compact, /new, /clear, etc.

    Expects self to have: agent_name, memory, formatter, memory_manager.
    """

    # Supported conversation commands.
    SYSTEM_COMMANDS = frozenset(
        {
            "compact",
            "new",
            "clear",
            "history",
            "compact_str",
            "auto_memory_status",
            "message",
            "dump_history",
            "load_history",
            "proactive",
            "plan",
            "system_prompt",
            "reme",
        },
    )

    def is_conversation_command(self, query: str | None) -> bool:
        """Check if the query is a conversation system command.

        ``/plan <description>`` (with arguments) is NOT a command — it
        passes through the runner to activate plan mode.  Only bare
        ``/plan`` is treated as a status command.

        Args:
            query: User query string

        Returns:
            True if query is a system command
        """
        if not isinstance(query, str) or not query.startswith("/"):
            return False
        stripped = query.strip().lstrip("/")
        parts = stripped.split(" ", 1)
        cmd = parts[0] if parts else ""
        if cmd == "plan" and len(parts) > 1 and parts[1].strip():
            return False
        return cmd in self.SYSTEM_COMMANDS


class CommandHandler(ConversationCommandHandlerMixin):
    """Handler for system commands (uses ConversationCommandHandlerMixin)."""

    def __init__(
        self,
        agent_name: str,
        agent: "Agent | None" = None,
        memory_manager: "BaseMemoryManager | None" = None,
        offloader: Any = None,
        *,
        state: "AgentState | None" = None,
        agent_id: str = "default",
        workspace_dir: str | None = None,
        scroll_state: dict | None = None,
        session_id: str | None = None,
        context_generation: int = 0,
        prompt_context: Any = None,
        reme_action_authorizer: ReMeActionAuthorizer | None = None,
    ):
        """Initialize command handler.

        Can be constructed in two modes:

        1. **Agent-backed**: pass ``agent`` — state is read from
           ``agent.state``.
        2. **Standalone**: pass ``state`` directly — no
           agent instance required.  Used by slash command adapters that
           load state from session before agent construction.

        Args:
            agent_name: Name of the agent for message creation.
            agent: The owning agent (optional in standalone mode).
            memory_manager: Optional long-term memory manager (ReMe).
            offloader: Optional offloader for persisting context to disk.
            state: Direct AgentState (standalone mode). Mutually
                exclusive with ``agent``.
            agent_id: Agent ID for config loading (standalone mode).
            workspace_dir: Workspace directory (standalone mode) — needed to
                open the conversation DB when ``/compact`` runs under the
                scroll strategy.
            scroll_state: The session's persisted scroll checkpoint block, used
                to seed a standalone ``/compact`` so its eviction index stays
                continuous with prior compactions.
            prompt_context: Optional runtime HookContext used to rebuild
                the current system prompt in standalone slash-command mode.
        """
        if agent is not None and state is not None:
            raise ValueError(
                "agent and state are mutually exclusive; "
                "pass one or the other",
            )
        self.agent_name = agent_name
        self._agent = agent
        self._state_direct: "AgentState | None" = state
        self._agent_id = agent_id
        self.memory_manager: "BaseMemoryManager" = memory_manager
        self._offloader = offloader
        self._workspace_dir = workspace_dir
        self._scroll_state = scroll_state
        self._session_id = session_id
        self._context_generation = context_generation
        self._prompt_context = prompt_context
        self._reme_action_authorizer = reme_action_authorizer
        # Set by a standalone scroll ``/compact`` to the manager's refreshed
        # checkpoint, so the adapter can persist it back to the session.
        self._updated_scroll_state: dict | None = None

    @property
    def updated_scroll_state(self) -> dict | None:
        """The scroll checkpoint a standalone ``/compact`` produced, if any.

        ``None`` means no scroll compaction ran (native strategy, agent-backed
        mode, or a non-compacting command); the caller should then leave the
        session's existing scroll block untouched.
        """
        return self._updated_scroll_state

    def _get_agent_config(self):
        """Get hot-reloaded agent config."""
        if self.memory_manager is not None:
            return load_agent_config(self.memory_manager.agent_id)
        return load_agent_config(self._agent_id)

    async def _get_agent_config_async(self):
        """Get hot-reloaded agent config without blocking the event loop."""
        return await run_sync_io(self._get_agent_config)

    async def _get_runtime_config_async(self, config=None):
        """Apply conversation settings to a fresh, non-persistent config."""
        if config is None:
            config = await self._get_agent_config_async()
        if self._prompt_context is not None:
            config = await apply_session_thinking(self._prompt_context, config)
        return config

    # ------------------------------------------------------------------
    # State accessors — short-term memory lives on ``agent.state``
    # or the directly-provided ``_state_direct``.
    # ------------------------------------------------------------------

    @property
    def _state(self):
        """AgentState — from direct reference or agent.state."""
        if self._state_direct is not None:
            return self._state_direct
        return self._agent.state

    def _get_summary(self) -> str:
        """Read ``state.summary`` (string only — defensive against list
        form)."""
        s = self._state.summary
        return s if isinstance(s, str) else ""

    def _set_summary(self, value: str) -> None:
        """Write the rolling compaction summary."""
        self._state.summary = value or ""

    async def _reset_modes(
        self,
    ) -> None:
        """Reset mode-owned state on /new or /clear."""
        ctx = self._prompt_context
        if ctx is None:
            clear_pending_gate_state(self._agent)
            return
        if getattr(ctx, "agent", None) is None and self._agent is not None:
            ctx.agent = self._agent

        for mode in getattr(
            getattr(getattr(ctx, "workspace", None), "plugins", None),
            "modes",
            [],
        ):
            try:
                await mode.on_conversation_reset(ctx)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "mode '%s' reset raised",
                    getattr(mode, "name", "?"),
                    exc_info=True,
                )
        clear_pending_gate_state(getattr(ctx, "agent", None) or self._agent)

    def is_command(self, query: str | None) -> bool:
        """Check if the query is a system command (alias for mixin)."""
        return self.is_conversation_command(query)

    async def _make_system_msg(
        self,
        text: str,
        metadata: dict | None = None,
    ) -> Msg:
        """Create a system response message.

        Args:
            text: Message text content
            metadata: Optional structured metadata for downstream consumers

        Returns:
            System message
        """
        return Msg(
            name=self.agent_name,
            role="assistant",
            content=[TextBlock(type="text", text=text)],
            metadata=metadata or {},
        )

    def _has_memory_manager(self) -> bool:
        """Return whether a functional memory manager is enabled."""
        manager = self.memory_manager
        return manager is not None and getattr(manager, "enabled", True)

    def _current_session_id(self) -> str:
        """Resolve the active session id on a best-effort basis.

        Prefers the explicitly-injected ``session_id`` (standalone slash
        command mode), falls back to ``state.session_id``, and finally to the
        request-scoped ``get_current_session_id()`` ContextVar (seeded by the
        contextvars setup hook). The last fallback covers reconstructed-state
        paths where ``state.session_id`` is absent but the dispatching request
        carried one. Command-triggered memory archival relies on this so ReMe
        ``auto_memory`` never runs with an empty ``session_id``.
        """
        from ..app.agent_context import get_current_session_id

        return str(
            self._session_id
            or getattr(self._state, "session_id", "")
            or get_current_session_id()
            or "",
        )

    def _forced_context_config(self, agent: "Agent"):
        """Clone the agent's ContextConfig for a manual ``/compact``.

        Only drops ``trigger_ratio`` so compaction runs now instead of waiting
        for the auto threshold. The ``reserve_ratio`` recent-tail budget is
        left untouched, so a manual ``/compact`` keeps the same tail as auto
        compaction under both strategies. (A side effect: a conversation that
        already fits inside the reserve has nothing to evict, so ``/compact``
        reports "nothing to compact" — which is honest, it doesn't need
        compacting.) Falls back to the agent's config if cloning fails."""
        base = getattr(agent, "context_config", None)
        if base is None:
            return None
        update: dict[str, Any] = {"trigger_ratio": _FORCE_TRIGGER_RATIO}
        try:
            return base.model_copy(update=update)
        except Exception:
            logger.warning(
                "Could not clone context_config to force /compact; "
                "falling back to the auto-gated config.",
            )
            return base

    @staticmethod
    def _compact_instructions(args: str) -> HintBlock | None:
        """Build bounded, secret-safe guidance for one manual compaction."""
        safe_hint = redact_secrets(args.strip())[:_MAX_COMPACT_HINT_CHARS]
        if not safe_hint:
            return None
        return HintBlock(hint=safe_hint, source="user")

    async def _process_compact(  # pylint: disable=too-many-statements
        self,
        messages: list[Msg],
        args: str = "",
    ) -> Msg:
        """Process /compact command.

        Delegates to agentscope's native ``Agent.compress_context()``.
        In standalone mode (no agent instance), a temporary lightweight
        Agent is built to perform the compression.
        """
        if not messages:
            return await self._make_system_msg(
                "📭 **No messages to compact.**\n\n"
                "- Current memory is empty\n"
                "- No action taken",
            )

        agent_config = await self._get_agent_config_async()
        compact_config = (
            agent_config.running.light_context_config.context_compact_config
        )
        if not compact_config.enabled:
            return await self._make_system_msg(
                "🚫 **Compact skipped.**\n\n"
                "- Context compaction is disabled in config\n"
                "- Enable `light_context_config."
                "context_compact_config.enabled` "
                "to use `/compact`",
            )

        agent = self._agent
        if agent is None:
            agent = await self._build_tmp_agent(agent_config)
            if agent is None:
                return await self._make_system_msg(
                    "🚫 **Compact failed — could not initialise model.**\n\n"
                    "- Check that an active model is configured",
                )

        # Manual command: force compaction, and measure before/after so the
        # reply reports what was actually evicted.
        forced_cfg = self._forced_context_config(agent)
        instructions = self._compact_instructions(args)
        before = len(self._state.context)
        # Scroll keeps its compaction map in the eviction index
        # (``state.summary`` stays empty); native fills ``state.summary``.
        # Capture whichever applies.
        index_text = ""
        continuation_text = ""
        compress_stats: dict = {}
        previous_state = self._state.model_copy(deep=True)
        manager = getattr(self._agent, "_context_manager", None)
        previous_scroll = (
            manager.to_dict()
            if manager is not None and hasattr(manager, "to_dict")
            else None
        )
        try:
            # Agent-backed mode: ``QwenPawAgent.compress_context`` already
            # routes to scroll or native by itself. Standalone mode builds a
            # bare AgentScope ``Agent`` whose ``compress_context`` is always
            # native, so under the scroll strategy we drive the scroll manager
            # directly here. Native sessions fall through untouched.
            scroll_mgr = (
                await self._build_standalone_scroll_manager(
                    agent_config,
                )
                if self._agent is None
                else None
            )
            if scroll_mgr is not None:
                try:
                    scroll_mgr.load_state(self._scroll_state or {})
                    await scroll_mgr.compress(
                        agent,
                        forced_cfg,
                        instructions=instructions,
                    )
                    self._updated_scroll_state = scroll_mgr.to_dict()
                    index_text = scroll_mgr.describe_index()
                    continuation_text = scroll_mgr.describe_summary()
                    compress_stats = dict(scroll_mgr.last_compress)
                finally:
                    await run_sync_io(scroll_mgr.close)
            else:
                with manual_compact_memory_by_handler():
                    await agent.compress_context(
                        forced_cfg,
                        instructions=instructions,
                    )
                index_text = self._scroll_index_text(agent)
                continuation_text = self._scroll_summary_text(agent)
                cm = getattr(agent, "_context_manager", None)
                compress_stats = dict(
                    getattr(cm, "last_compress", None) or {},
                )
        except (Exception, asyncio.CancelledError) as e:
            for field in type(previous_state).model_fields:
                setattr(self._state, field, getattr(previous_state, field))
            self._updated_scroll_state = None
            if previous_scroll is not None:
                manager.load_state(previous_scroll)
            if isinstance(e, asyncio.CancelledError):
                raise
            logger.exception("compress_context failed: %s", e)
            return await self._make_system_msg(
                f"❌ **Compact Failed!**\n\n- Reason: {e}\n"
                "- Try again with `/compact` after addressing the error.",
            )

        after = len(self._state.context)
        inferred_evicted = max(0, before - after)
        evicted = int(
            compress_stats.get("evicted", inferred_evicted) or 0,
        )
        if self._has_memory_manager():
            self.memory_manager.submit_auto_memory(
                messages=messages,
                trigger="compact",
                session_id=self._current_session_id(),
            )
            self._discard_submitted_pending_markers(messages)

        summary = self._get_summary()
        folded = int(compress_stats.get("folded", 0) or 0)
        if evicted == 0 and folded == 0 and (bool(index_text) or not summary):
            return await self._make_system_msg(
                "ℹ️ **Nothing to compact.**\n\n"
                f"- Context is already minimal ({before} message(s))\n"
                "- No turns were evicted",
            )
        if index_text:
            summary_line = (
                "- Continuation summary: available via `/compact_str`\n"
                if continuation_text
                else "- Continuation summary: unavailable; archived "
                "turns remain recoverable\n"
            )
            detail = (
                f"{summary_line}"
                "- Older turns remain recoverable through Scroll history\n"
            )
        else:
            detail = f"**Compressed Summary:**\n{summary}\n" if summary else ""
        # The fold rewrites tool results in place (message count unchanged),
        # so it must be reported explicitly — a fold-only run used to claim
        # "Nothing to compact" while live outputs were replaced with stubs.
        folded_line = (
            f"- Tool results folded to recall stubs: {folded}\n"
            if folded
            else ""
        )
        action_label = (
            "Messages archived"
            if compress_stats or index_text
            else "Messages compacted"
        )
        return await self._make_system_msg(
            f"✅ **Compact Complete!**\n\n"
            f"- {action_label}: {evicted}\n"
            f"{folded_line}"
            f"{detail}",
        )

    def _discard_submitted_pending_markers(
        self,
        messages: list[Msg],
    ) -> None:
        """Remove pending turns covered by the manual compact task."""
        submitted = {msg.id for msg in messages if msg.id}
        discard_auto_memory_turns(self._state, submitted)

    @staticmethod
    def _scroll_index_text(agent: "Agent") -> str:
        """Scroll eviction-index map for a live agent, or '' under native."""
        cm = getattr(agent, "_context_manager", None)
        if cm is not None and hasattr(cm, "describe_index"):
            value = cm.describe_index()
            return value if isinstance(value, str) else ""
        return ""

    @staticmethod
    def _scroll_summary_text(agent: "Agent") -> str:
        """Scroll continuation state for a live agent, else an empty string."""
        cm = getattr(agent, "_context_manager", None)
        if cm is not None and hasattr(cm, "describe_summary"):
            value = cm.describe_summary()
            return value if isinstance(value, str) else ""
        return ""

    def _stored_scroll_summary_text(self) -> str:
        """Render the persisted Scroll continuation state, if available."""
        if self._agent is not None:
            summary = self._scroll_summary_text(self._agent)
            if summary:
                return summary
        state = self._scroll_state
        raw_summary = (
            state.get("continuation_summary")
            if isinstance(state, dict)
            else None
        )
        if not isinstance(raw_summary, dict):
            for message in self._state.context:
                if (message.metadata or {}).get("has_compressed_summary"):
                    return message.get_text_content() or ""
            return ""
        summary = ContinuationSummary.from_dict(raw_summary)
        return summary.render() if summary is not None else ""

    async def _uses_scroll_context(self) -> bool:
        """Return whether the active light-context strategy is Scroll."""
        try:
            light_context = (
                await self._get_agent_config_async()
            ).running.light_context_config
        except Exception:
            return False
        return getattr(light_context, "strategy", "native") == "scroll"

    @staticmethod
    def _build_manual_context_config(agent_config: Any) -> Any:
        """Build the valid base ContextConfig for standalone compaction."""
        from agentscope.agent import ContextConfig

        ccc = agent_config.running.light_context_config.context_compact_config
        trigger_ratio = ccc.compact_threshold_ratio
        reserve_ratio = min(
            ccc.reserve_threshold_ratio,
            trigger_ratio - 0.000001,
        )
        return ContextConfig(
            trigger_ratio=trigger_ratio,
            reserve_ratio=reserve_ratio,
        )

    async def _build_tmp_agent(
        self,
        agent_config: Any | None = None,
    ) -> "Agent | None":
        """Build a minimal Agent for standalone compression.

        Shares ``self._state`` so compression side-effects (summary,
        context trimming, offloading) are reflected immediately.
        """
        try:
            from agentscope.agent import Agent, InjectionConfig

            from ..agents.model_factory import create_model_and_formatter_async

            agent_config = await self._get_runtime_config_async(agent_config)
            model, _fmt = await create_model_and_formatter_async(
                agent_id=agent_config.id,
                agent_config=agent_config,
                model_slot_override=request_model_override(
                    getattr(self._prompt_context, "request", None),
                ),
            )

            return Agent(
                name="compactor",
                model=model,
                system_prompt=await self._get_current_system_prompt(
                    agent_config,
                ),
                state=self._state,
                offloader=self._offloader,
                context_config=self._build_manual_context_config(
                    agent_config,
                ),
                injection_config=InjectionConfig(
                    inject_runtime_state=False,
                ),
            )
        except Exception:
            logger.exception("Failed to build temporary agent for /compact")
            return None

    async def _build_standalone_scroll_manager(self, agent_config: Any):
        """Build a ScrollContextManager for a standalone ``/compact``.

        Returns ``None`` unless the strategy is ``scroll`` and a workspace is
        known — in which case the caller stays on native compression. The
        manager opens the conversation database; the caller must
        ``close()`` it. No model is needed at construction (compaction reads it
        from the agent passed to ``compress``).
        """
        lcc = agent_config.running.light_context_config
        if (
            getattr(lcc, "strategy", "native") != "scroll"
            or not self._workspace_dir
        ):
            return None
        try:
            from .context.scroll.history import HistoryStore
            from .context.scroll.manager import ScrollContextManager

            # Must match the id normal turns persist under (the builder uses
            # ``ctx.session_id``), so these rows align with the live history.
            session_id = (
                self._session_id
                or getattr(self._state, "session_id", "")
                or "local"
            )
            request = getattr(self._prompt_context, "request", None)
            if is_ephemeral_request(request):
                db_path = (
                    Path(self._workspace_dir) / lcc.scroll_config.db_filename
                )
            else:
                db_path = await run_sync_io(
                    resolve_session_database_path,
                    self._workspace_dir,
                    session_id=session_id,
                    user_id=getattr(request, "user_id", "") or session_id,
                    channel=getattr(request, "channel", "") or "",
                )
            if db_path is None:
                raise FileNotFoundError("conversation database is missing")
            history = await run_sync_io(HistoryStore, db_path)
            if self._context_generation > 0:
                session_id = (
                    f"{session_id}\x1fcontext:{self._context_generation}"
                )
            return ScrollContextManager(
                history=history,
                session_id=session_id,
                agent_id=self._agent_id,
                # Already gated: the adapter only supplies an offloader when
                # ``offload_dialog`` is on, so this archives iff configured.
                offloader=self._offloader,
                summary_timeout_seconds=lcc.scroll_config.summary_timeout_seconds,
            )
        except Exception:
            logger.exception("Failed to build scroll manager for /compact")
            return None

    async def _process_new(self, messages: list[Msg], _args: str = "") -> Msg:
        """Process /new command."""
        await self._reset_modes()
        if not messages:
            self._set_summary("")
            self._reset_scroll_state()
            reset_auto_memory_turn_state(self._state)
            return await self._make_system_msg(
                "**No messages for auto-memory.**\n\n"
                "- Current memory is empty\n"
                "- Compressed summary is clear\n"
                "- Plan state cleared\n"
                "- No action taken",
                metadata={"context_reset": True, "clear_plan": True},
            )
        if not self._has_memory_manager():
            return await self._make_system_msg(
                "**Memory Manager Disabled**\n\n"
                "- Cannot start new conversation with summary\n"
                "- Enable memory manager to use this feature",
            )

        self.memory_manager.submit_auto_memory(
            messages=messages,
            trigger="new",
            session_id=self._current_session_id(),
        )
        self._set_summary("")

        await self._persist_and_clear()
        reset_auto_memory_turn_state(self._state)
        return await self._make_system_msg(
            "**New Conversation Started!**\n\n"
            "- Auto-memory task started in background\n"
            "- Plan state cleared\n"
            "- Ready for new conversation",
            metadata={"context_reset": True, "clear_plan": True},
        )

    async def _process_clear(
        self,
        _messages: list[Msg],
        _args: str = "",
    ) -> Msg:
        """Process /clear command."""
        await self._persist_and_clear()
        self._set_summary("")
        reset_auto_memory_turn_state(self._state)
        await self._reset_modes()
        return await self._make_system_msg(
            "**Context Reset!**\n\n"
            "- Compressed summary reset\n"
            "- Active model context is now empty\n"
            "- Plan state cleared",
            metadata={"context_reset": True, "clear_plan": True},
        )

    def _reset_scroll_state(self) -> None:
        """Discard bookkeeping when the command replaces the context."""
        self._scroll_state = None
        self._updated_scroll_state = None
        manager = getattr(self._agent, "_context_manager", None)
        if manager is not None and hasattr(manager, "load_state"):
            manager.load_state({})

    async def _persist_and_clear(self) -> None:
        """Persist current context to disk via offloader, then clear."""
        state = self._state
        if state.context and self._offloader is not None:
            try:
                session_id = getattr(state, "session_id", "") or ""
                await self._offloader.offload_context(
                    session_id,
                    list(state.context),
                )
            except Exception as e:
                logger.warning("offloader.offload_context failed: %s", e)
        state.context.clear()
        self._reset_scroll_state()

    async def _process_compact_str(
        self,
        _messages: list[Msg],
        _args: str = "",
    ) -> Msg:
        """Process /compact_str command to show compressed summary."""
        if await self._uses_scroll_context():
            summary = self._stored_scroll_summary_text()
            if not summary:
                return await self._make_system_msg(
                    "**No Continuation Summary**\n\n"
                    "- Scroll has not generated a continuation summary yet\n"
                    "- Use `/compact` or wait for auto-compaction\n"
                    "- Archived turns remain recoverable through Scroll "
                    "history",
                )
            return await self._make_system_msg(
                f"**Continuation Summary**\n\n{summary}",
            )

        summary = self._get_summary()
        if not summary:
            return await self._make_system_msg(
                "**No Compressed Summary**\n\n"
                "- No summary has been generated yet\n"
                "- Use /compact or wait for auto-compaction",
            )
        return await self._make_system_msg(
            f"**Compressed Summary**\n\n{summary}",
        )

    async def _process_history(
        self,
        _messages: list[Msg],
        _args: str = "",
    ) -> Msg:
        """Process /history command."""
        if _args.strip().lower() == "compact":
            from .context.scroll.report import CompactionReport

            manager = getattr(self._agent, "_context_manager", None)
            report = getattr(manager, "compaction_report", None)
            if not isinstance(report, CompactionReport):
                state = self._scroll_state
                report = CompactionReport.restore(
                    state.get("compaction_report")
                    if isinstance(state, dict)
                    else None,
                )
            return await self._make_system_msg(report.render())

        agent_config = await self._get_runtime_config_async()
        running_config = agent_config.running
        from .utils import get_token_counter

        history_str = await format_history_str(
            self._state,
            get_token_counter(agent_config),
            (await run_sync_io(get_model_max_input_length, agent_config)),
        )

        # Truncate if too long
        if len(history_str) > running_config.history_max_length:
            half = running_config.history_max_length // 2
            history_str = f"{history_str[:half]}\n...\n{history_str[-half:]}"

        history_str += (
            "\n\n---\n\n- Use /message <index> to view full message content"
        )

        # Add compact summary hint if available
        if self._get_summary():
            history_str += "\n- Use /compact_str to view full compact summary"

        return await self._make_system_msg(history_str)

    async def _process_system_prompt(
        self,
        _messages: list[Msg],
        _args: str = "",
    ) -> Msg:
        """Process /system_prompt command to show current system prompt."""
        prompt = await self._get_current_system_prompt()
        if not prompt:
            return await self._make_system_msg(
                "**No System Prompt**\n\n"
                "- Current system prompt is empty or unavailable",
            )
        return await self._make_system_msg(
            f"**System Prompt**\n\n```text\n{prompt}\n```",
        )

    async def _get_current_system_prompt(self, agent_config=None) -> str:
        """Return the active system prompt when possible.

        In agent-backed mode, ask AgentScope for its dynamic system prompt
        so skill/offloader/middleware injections are included. In standalone
        slash-command mode, rebuild the prompt from the current HookContext.
        """
        agent = self._agent
        if agent is not None:
            get_system_prompt = getattr(agent, "_get_system_prompt", None)
            if callable(get_system_prompt):
                try:
                    return (await get_system_prompt()) or ""
                except Exception as e:
                    logger.warning("agent._get_system_prompt failed: %s", e)

            prompt = getattr(agent, "_system_prompt", None)
            if isinstance(prompt, str):
                return prompt

        ctx = self._prompt_context
        if ctx is not None:
            try:
                from ..runtime.builder import AgentBuilder

                builder = AgentBuilder(
                    app_services=getattr(ctx, "app_services", None),
                )
                if agent_config is None:
                    agent_config = await self._get_runtime_config_async()
                return await run_sync_io(
                    builder.build_prompt,
                    ctx,
                    agent_config,
                )
            except Exception as e:
                logger.warning("rebuild system prompt failed: %s", e)

        return ""

    async def _process_auto_memory_status(
        self,
        _messages: list[Msg],
        _args: str = "",
    ) -> Msg:
        """Process /auto_memory_status to show queued task status."""
        if not self._has_memory_manager():
            return await self._make_system_msg(
                "**Memory Manager Disabled**\n\n"
                "- Cannot list auto-memory task status\n"
                "- Enable memory manager to use this feature",
            )

        task_list = self.memory_manager.list_auto_memory_tasks()
        if not task_list:
            return await self._make_system_msg(
                "**No Auto-memory Tasks**\n\n"
                "- No auto-memory tasks have been started",
            )

        status_lines = ["**Auto-memory Task Status**\n\n"]
        for info in task_list:
            status_lines.append(
                f"- **{info['task_id']}**\n"
                f"  - Start: {info['start_time']}\n"
                f"  - Trigger: {info['trigger']}\n"
                f"  - Status: {info['status']}\n",
            )
            if info["status"] == "completed" and info["result"]:
                status_lines.append(f"  - Result: {info['result'][:200]}...\n")
            elif info["status"] == "failed" and info["error"]:
                status_lines.append(f"  - Error: {info['error']}\n")

        return await self._make_system_msg("".join(status_lines))

    # The early returns keep each user-facing validation failure explicit.
    # pylint: disable=too-many-return-statements,too-many-branches
    async def _process_reme(
        self,
        messages: list[Msg],
        args: str = "",
    ) -> Msg:
        """Run a chat-safe ``/reme <action> key=value`` command.

        The backend catalog is intersected with an explicit chat allowlist;
        ReMe's ``enable_serve`` flag alone does not grant chat authorization.
        Allowed actions normally pass through to :class:`MemoryActionProvider`.
        The ``auto_memory`` action is the one host-managed exception: QwenPaw
        selects reply groups from the current conversation and submits them
        through the shared auto-memory queue.
        """
        if not self._has_memory_manager():
            return await self._make_reme_system_msg(
                "**Memory Manager Disabled**\n\n"
                "- Cannot run ReMe commands\n"
                "- Set `memory_manager_backend` to `remelight` and restart "
                "QwenPaw to enable this feature",
            )

        action_provider = self.memory_manager
        if not isinstance(action_provider, MemoryActionProvider):
            return await self._make_reme_system_msg(
                "**ReMe Unavailable**\n\n"
                "- This memory backend does not expose callable actions",
            )

        try:
            tokens = shlex.split(args)
        except ValueError as exc:
            return await self._make_reme_system_msg(
                f"**Invalid ReMe Command**\n\n- Error: {exc}",
            )

        try:
            actions = await action_provider.list_actions()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not list ReMe actions: %s", exc)
            return await self._make_reme_system_msg(
                f"**ReMe Unavailable**\n\n- Error: {exc}",
            )

        actions = {
            name: spec
            for name, spec in actions.items()
            if name in _REME_CHAT_SAFE_ACTIONS
        }
        if not actions:
            return await self._make_reme_system_msg(
                "**ReMe Unavailable**\n\n"
                "- ReMe is not started or this memory backend does not "
                "support ReMe commands",
            )

        if not tokens or tokens[0].lower() == "help":
            return await self._make_reme_system_msg(
                self._format_reme_help(actions),
            )

        try:
            action = parse_action(tokens[0])
            kwargs = parse_kwargs(*tokens[1:])
        except (TypeError, ValueError) as exc:
            return await self._make_reme_system_msg(
                "**Invalid ReMe Command**\n\n"
                f"- Error: {exc}\n"
                "- Usage: `/reme <action> key=value`",
            )

        if action not in actions:
            return await self._make_reme_system_msg(
                f"**Unknown ReMe Action: `{action}`**\n\n"
                "- Run `/reme help` to list available actions",
            )

        if action == "auto_memory":
            return await self._process_reme_auto_memory(messages, kwargs)

        # ``show_metadata`` controls QwenPaw's rendering and is deliberately
        # removed before the remaining arguments are validated by ReMe.
        show_metadata = kwargs.pop("show_metadata", False)
        if not isinstance(show_metadata, bool):
            return await self._make_reme_system_msg(
                "**Invalid ReMe Command**\n\n"
                "- `show_metadata` must be a boolean value",
            )

        if action in _REME_APPROVAL_REQUIRED_ACTIONS:
            authorizer = self._reme_action_authorizer
            if authorizer is None:
                return await self._make_reme_system_msg(
                    f"**ReMe `{action}` Not Approved**\n\n"
                    "- This action requires explicit user approval",
                )
            try:
                approved = await authorizer(action, dict(kwargs))
            except Exception:  # noqa: BLE001
                logger.exception(
                    "ReMe action authorization failed: %s",
                    action,
                )
                approved = False
            if not approved:
                return await self._make_reme_system_msg(
                    f"**ReMe `{action}` Not Approved**\n\n"
                    "- The approval was denied or timed out",
                )

        try:
            response = await action_provider.run_action(action, **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.exception("ReMe action failed: %s", action)
            return await self._make_reme_system_msg(
                f"**ReMe `{action}` Failed**\n\n- Error: {exc}",
            )

        if response is None:
            return await self._make_reme_system_msg(
                f"**ReMe `{action}` Unavailable**\n\n"
                "- ReMe stopped before the action could run",
            )

        body, metadata = await run_sync_io(
            self._render_reme_action_response,
            action,
            response,
            show_metadata=show_metadata,
        )
        return await self._make_system_msg(
            body,
            metadata=metadata,
        )

    # pylint: disable=too-many-return-statements
    async def _process_reme_auto_memory(
        self,
        messages: list[Msg],
        kwargs: dict[str, Any],
    ) -> Msg:
        """Select recent replies for host-managed ``auto_memory``."""
        unknown = sorted(set(kwargs).difference({"count", "memory_hint"}))
        if unknown:
            return await self._make_reme_system_msg(
                "**Invalid ReMe `auto_memory` Command**\n\n"
                "- Unknown argument(s): " + ", ".join(unknown),
            )

        count = kwargs.get("count", 1)
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            return await self._make_reme_system_msg(
                "**Invalid Count**\n\n"
                "- `count` must be a positive integer\n"
                "- Example: `/reme auto_memory count=2`",
            )

        memory_hint = kwargs.get("memory_hint", "")
        if not isinstance(memory_hint, str):
            return await self._make_reme_system_msg(
                "**Invalid Memory Hint**\n\n"
                "- `memory_hint` must be a string",
            )

        reply_ids = self._latest_reply_ids(messages, count=count)
        if not reply_ids:
            return await self._make_reme_system_msg(
                "**No Reply Messages Found**\n\n"
                "- No assistant replies are available to memorize",
            )

        memory_messages = self._messages_for_reply_ids(
            messages,
            reply_ids=reply_ids,
        )
        if not memory_messages:
            return await self._make_reme_system_msg(
                "**No Messages Found**\n\n"
                "- Could not build a message range for the selected replies",
            )

        try:
            self.memory_manager.submit_auto_memory(
                memory_messages,
                trigger="manual",
                session_id=self._current_session_id(),
                reply_id=reply_ids[-1],
                reply_ids=reply_ids,
                memory_hint=memory_hint,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("manual auto-memory failed: %s", exc)
            return await self._make_reme_system_msg(
                f"**ReMe `auto_memory` Failed**\n\n- Error: {exc}",
            )

        return await self._make_reme_system_msg(
            "**ReMe `auto_memory` Started**\n\n"
            f"- Reply groups: {len(reply_ids)}\n"
            f"- Messages submitted: {len(memory_messages)}",
        )

    @staticmethod
    def _format_reme_help(actions: dict[str, MemoryActionSpec]) -> str:
        """Render the filtered live ReMe catalog as slash-command help."""
        lines = [
            "**ReMe Commands**",
            "",
            "Usage: `/reme <action> key=value`",
            "",
        ]
        for name in sorted(actions):
            spec = actions[name]
            parameters = spec.get("parameters") or {}
            properties = parameters.get("properties") or {}
            required = set(parameters.get("required") or ())
            rendered = [
                f"{key}={schema.get('type', 'value')}"
                f"{'*' if key in required else ''}"
                for key, schema in sorted(properties.items())
            ]
            if name == "auto_memory":
                rendered = ["count=integer", "memory_hint=string"]
            signature = " ".join(rendered)
            description = str(spec.get("description") or "").strip()
            line = f"- `/reme {name}"
            if signature:
                line += f" {signature}"
            line += "`"
            if description:
                line += f" — {description}"
            lines.append(line)
        lines.extend(
            [
                "",
                "Arguments marked with `*` are required. Add "
                "`show_metadata=true` to display action metadata.",
                "For arrays and objects, use JSON inside single quotes: "
                '`tags=\'["Alice","Project_A"]\'` or '
                '`filter=\'{"kind":"decision"}\'`.',
            ],
        )
        return "\n".join(lines)

    @staticmethod
    def _stringify_reme_value(value: Any) -> str:
        """Render a ReMe value as plain text without imposing a size limit."""
        if value is None:
            return ""
        if isinstance(value, str):
            return value.strip()
        try:
            return json.dumps(
                value,
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        except (TypeError, ValueError):
            return str(value)

    @classmethod
    def _render_reme_action_response(
        cls,
        action: str,
        response: Any,
        *,
        show_metadata: bool,
    ) -> tuple[str, dict]:
        """Serialize and bound an action result in a worker thread."""
        answer = cls._stringify_reme_value(getattr(response, "answer", ""))
        metadata = cls._bound_reme_metadata(
            dict(getattr(response, "metadata", None) or {}),
        )
        if not getattr(response, "success", False):
            body = (
                f"**ReMe `{action}` Failed**\n\n"
                f"{answer or 'Unknown ReMe error'}"
            )
            return cls._bound_reme_output(body), metadata

        body = f"**ReMe `{action}` Complete**"
        if answer:
            body += f"\n\n{answer}"
        if show_metadata and metadata:
            body += "\n\n**Metadata**\n\n" + cls._stringify_reme_value(
                metadata,
            )
        if action == "status":
            body += (
                "\n\n⚠️ ReMe estimates storage components independently; "
                "shared objects may be counted more than once, so their "
                "total should not be compared directly with process RSS."
            )
        return cls._bound_reme_output(body), metadata

    @classmethod
    def _bound_reme_metadata(cls, metadata: dict[str, Any]) -> dict[str, Any]:
        """Return JSON-safe metadata with a bounded transport footprint."""
        if not metadata:
            return {}
        try:
            rendered = json.dumps(
                metadata,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            )
            normalized = json.loads(rendered)
        except (TypeError, ValueError, RecursionError):
            rendered = repr(metadata)
            normalized = None

        if (
            normalized is not None
            and len(rendered) <= _MAX_REME_METADATA_CHARS
        ):
            return normalized

        marker: dict[str, Any] = {
            "qwenpaw_truncated": True,
            "preview": "",
        }
        overhead = len(
            json.dumps(marker, ensure_ascii=False, separators=(",", ":")),
        )
        marker["preview"] = rendered[
            : max(0, _MAX_REME_METADATA_CHARS - overhead)
        ]
        # Escaping can make the JSON representation longer than the source
        # preview. Tighten it until the serialized metadata fits the cap.
        while (
            len(
                json.dumps(marker, ensure_ascii=False, separators=(",", ":")),
            )
            > _MAX_REME_METADATA_CHARS
        ):
            marker["preview"] = marker["preview"][:-256]
        return marker

    async def _make_reme_system_msg(
        self,
        value: Any,
        metadata: dict | None = None,
    ) -> Msg:
        """Create one uniformly bounded ReMe response off the event loop."""
        rendered = await run_sync_io(self._bound_reme_output, value)
        return await self._make_system_msg(rendered, metadata=metadata)

    @classmethod
    def _bound_reme_output(cls, value: Any) -> str:
        """Render one complete ReMe reply within the chat-safe size limit.

        Structured values deliberately remain unfenced. This lets callers
        compose the action title, answer, optional metadata, and notes before
        applying one final limit without producing unterminated Markdown.
        """
        rendered = cls._stringify_reme_value(value)
        if len(rendered) <= _MAX_REME_OUTPUT_CHARS:
            return rendered
        content_budget = _MAX_REME_OUTPUT_CHARS - len(
            _REME_TRUNCATION_SUFFIX,
        )
        return rendered[:content_budget] + _REME_TRUNCATION_SUFFIX

    def _latest_reply_ids(
        self,
        messages: list[Msg],
        *,
        count: int,
    ) -> list[str]:
        """Return latest assistant reply ids in chronological order."""
        reply_ids: list[str] = []
        for msg in reversed(messages):
            if msg.role != "assistant" or msg.name != self.agent_name:
                continue
            if not msg.id:
                continue
            reply_ids.append(msg.id)
            if len(reply_ids) >= count:
                break
        reply_ids.reverse()
        if reply_ids:
            return reply_ids

        # Standalone slash-command handling may not have the exact runtime
        # agent name available for older sessions.  Fall back to assistant
        # messages by role/id instead of reporting that no reply exists.
        for msg in reversed(messages):
            if msg.role != "assistant" or not msg.id:
                continue
            reply_ids.append(msg.id)
            if len(reply_ids) >= count:
                break
        reply_ids.reverse()
        return reply_ids

    def _messages_for_reply_ids(
        self,
        messages: list[Msg],
        *,
        reply_ids: list[str],
    ) -> list[Msg]:
        targets = set(reply_ids)
        if not targets:
            return []

        first_idx: int | None = None
        last_idx: int | None = None
        for idx, msg in enumerate(messages):
            if msg.role == "assistant" and msg.id in targets:
                if first_idx is None:
                    first_idx = idx
                last_idx = idx

        if first_idx is None or last_idx is None:
            return []

        start_idx = 0
        for idx in range(first_idx - 1, -1, -1):
            msg = messages[idx]
            if msg.role == "assistant" and msg.id:
                start_idx = idx + 1
                break

        return messages[start_idx : last_idx + 1]

    async def _process_message(
        self,
        messages: list[Msg],
        args: str = "",
    ) -> Msg:
        """Process /message x command to show the nth message.

        Args:
            messages: List of messages in memory
            args: Command arguments (message index)

        Returns:
            System message with the requested message content
        """
        agent_config = await self._get_agent_config_async()
        history_max_length = agent_config.running.history_max_length

        if not args:
            return await self._make_system_msg(
                "**Usage: /message <index>**\n\n"
                "- Example: /message 1 (show first message)\n"
                f"- Available messages: 1 to {len(messages)}",
            )

        try:
            index = int(args.strip())
        except ValueError:
            return await self._make_system_msg(
                f"**Invalid Index: '{args}'**\n\n"
                "- Index must be a number\n"
                "- Example: /message 1",
            )

        if not messages:
            return await self._make_system_msg(
                "**No Messages Available**\n\n- Current memory is empty",
            )

        if index < 1 or index > len(messages):
            return await self._make_system_msg(
                f"**Index Out of Range: {index}**\n\n"
                f"- Available range: 1 to {len(messages)}\n"
                f"- Example: /message 1",
            )

        msg = messages[index - 1]

        # Handle content display with truncation
        content_str = str(msg.content)
        truncated = False
        if len(content_str) > history_max_length:
            half = history_max_length // 2
            content_str = f"{content_str[:half]}\n...\n{content_str[-half:]}"
            truncated = True

        truncation_hint = (
            "\n\n- Content truncated, use /dump_history to view full content"
            if truncated
            else ""
        )
        return await self._make_system_msg(
            f"**Message {index}/{len(messages)}**\n\n"
            f"- **Timestamp:** {msg.timestamp}\n"
            f"- **Name:** {msg.name}\n"
            f"- **Role:** {msg.role}\n"
            f"- **Content:**\n{content_str}{truncation_hint}",
        )

    async def _process_dump_history(
        self,
        messages: list[Msg],
        _args: str = "",
    ) -> Msg:
        """Process /dump_history command to save messages to a JSONL file.

        Args:
            messages: List of messages in memory
            _args: Command arguments (unused)

        Returns:
            System message with dump result
        """
        agent_config = await self._get_agent_config_async()
        history_file = Path(agent_config.workspace_dir) / DEBUG_HISTORY_FILE

        try:
            # Check if there's a compressed summary
            compressed_summary = (
                self._stored_scroll_summary_text()
                if await self._uses_scroll_context()
                else self._get_summary()
            )
            has_summary = bool(compressed_summary)

            # Build dump messages: summary first (if exists), then messages
            dump_messages = []
            if has_summary:
                summary_msg = Msg(
                    name="user",
                    role="user",
                    content=[TextBlock(type="text", text=compressed_summary)],
                    metadata={"has_compressed_summary": "true"},
                )
                dump_messages.append(summary_msg)

            if (
                has_summary
                and messages
                and (messages[0].metadata or {}).get("has_compressed_summary")
            ):
                messages = messages[1:]
            dump_messages.extend(messages)

            await run_sync_io(
                self._write_history_file,
                history_file,
                dump_messages,
            )

            logger.info(
                f"Dumped {len(dump_messages)} messages to {history_file}",
            )
            return await self._make_system_msg(
                f"**History Dumped!**\n\n"
                f"- Messages saved: {len(dump_messages)}\n"
                f"- Has summary: {has_summary}\n"
                f"- File: `{history_file}`",
            )
        except Exception as e:
            logger.exception(f"Failed to dump history: {e}")
            return await self._make_system_msg(
                f"**Dump Failed**\n\n" f"- Error: {e}",
            )

    async def _process_load_history(
        self,
        _messages: list[Msg],
        _args: str = "",
    ) -> Msg:
        """Process /load_history command to load messages from a JSONL file.

        Args:
            _messages: List of messages in memory (unused)
            _args: Command arguments (unused)

        Returns:
            System message with load result
        """
        agent_config = await self._get_agent_config_async()
        history_file = Path(agent_config.workspace_dir) / DEBUG_HISTORY_FILE

        if not await run_sync_io(history_file.exists):
            return await self._make_system_msg(
                f"**Load Failed**\n\n"
                f"- File not found: `{history_file}`\n"
                f"- Use /dump_history first to create the file",
            )

        try:
            loaded_messages, has_summary_marker = await run_sync_io(
                self._read_history_file,
                history_file,
            )

            uses_scroll = await self._uses_scroll_context()
            summary_content = ""
            if has_summary_marker and loaded_messages and not uses_scroll:
                summary_msg = loaded_messages.pop(0)
                summary_content = summary_msg.get_text_content() or ""

            # Imported Scroll summaries stay in context as ordinary messages.
            # They carry text, never another conversation's Recall pointers.
            self._state.context.clear()
            self._state.context.extend(loaded_messages)
            self._set_summary(summary_content)
            self._reset_scroll_state()

            # Auto-memory lifecycle data belongs to the context that was
            # replaced above.  Do not let pending turns, saved snapshots, or
            # search/seen caches from the previous history leak into the
            # loaded conversation.
            reset_auto_memory_turn_state(self._state)

            logger.info(
                f"Loaded {len(loaded_messages)} messages from {history_file}",
            )
            return await self._make_system_msg(
                f"**History Loaded!**\n\n"
                f"- Messages loaded: {len(loaded_messages)}\n"
                f"- Has summary: {has_summary_marker}\n"
                f"- File: `{history_file}`\n"
                f"- Memory cleared before loading",
                metadata={"context_reset": True},
            )
        except Exception as e:
            logger.exception(f"Failed to load history: {e}")
            return await self._make_system_msg(
                f"**Load Failed**\n\n" f"- Error: {e}",
            )

    @staticmethod
    def _write_history_file(
        history_file: Path,
        messages: list[Msg],
    ) -> None:
        """Write a debug history snapshot in a worker thread."""
        with open(history_file, "w", encoding="utf-8") as history_stream:
            for msg in messages:
                history_stream.write(
                    f"{json.dumps(msg.to_dict(), ensure_ascii=False)}\n",
                )

    @staticmethod
    def _read_history_file(history_file: Path) -> tuple[list[Msg], bool]:
        """Read a bounded debug history snapshot in a worker thread."""
        loaded_messages: list[Msg] = []
        has_summary_marker = False
        with open(history_file, encoding="utf-8") as history_stream:
            for index, line in enumerate(history_stream):
                line = line.strip()
                if not line:
                    continue
                msg = Msg.from_dict(json.loads(line))
                loaded_messages.append(msg)
                if (
                    index == 0
                    and msg.metadata.get("has_compressed_summary") == "true"
                ):
                    has_summary_marker = True
                if len(loaded_messages) >= MAX_LOAD_HISTORY_COUNT:
                    break
        return loaded_messages, has_summary_marker

    async def handle_conversation_command(self, query: str) -> Msg:
        """Process conversation system commands.

        Args:
            query: Command string (e.g., "/compact", "/new", "/message 5")

        Returns:
            System response message

        Raises:
            SystemCommandException: If command is not recognized
        """
        # Snapshot the current short-term context for the conversation
        # command (most handlers don't need the messages list; the ones
        # that do — /compact, /dump_history — read it once).
        messages = list(self._state.context)
        # Parse command and arguments
        parts = query.strip().lstrip("/").split(" ", maxsplit=1)
        command = parts[0]
        args = parts[1] if len(parts) > 1 else ""
        # Command arguments are user-controlled and may contain credentials
        # (for example, a /compact hint containing an API key).  Do not log
        # them: downstream handlers sanitize values for their own use, but
        # logging happens before that handler-specific processing.
        logger.info("Processing command: %s", command)

        handler = getattr(self, f"_process_{command}", None)
        if handler is None:
            raise SystemCommandException(
                message=f"Unknown command: {query}",
            )
        return await handler(messages, args)

    async def handle_command(self, query: str) -> Msg:
        """Process system commands (alias for handle_conversation_command)."""
        return await self.handle_conversation_command(query)

    async def _process_plan(
        self,
        _messages: list[Msg],
        _args: str = "",
    ) -> Msg:
        """Stub for the legacy ``/plan`` command — plan mode is currently
        unavailable in qwenpaw.
        """
        return await self._make_system_msg(
            "**Plan Mode**\n\n"
            "- Status: **temporarily unavailable**\n"
            "- Plan mode is being migrated to the new task system "
            "and will be available in a future update.",
        )

    async def _process_proactive(
        self,
        _messages: list[Msg],
        args: str = "",
    ) -> Msg:
        """Process /proactive command for proactive message feature."""
        args = args.strip().lower()
        from ..app.agent_context import get_current_agent_id
        from .memory import enable_proactive_for_session

        # Get current agent ID and language
        active_agent_id = get_current_agent_id()
        agent_config = await run_sync_io(
            load_agent_config,
            active_agent_id,
        )
        agent_lang = getattr(agent_config, "language", "en")

        # Define warnings in both languages
        warning_en = (
            "**NOTE**: In this mode, the agent bypasses tool "
            "protection mechanisms. Please note that the agent will "
            "read historical session memories and may take screenshots "
            "to obtain runtime environment information."
            "Proactive mode can be turned off via /proactive off."
        )

        warning_zh = (
            "**请注意**：在此模式下，代理会绕过工具保护机制。请注意，代理将会"
            "读取历史会话内存，并可能截取屏幕截图以获取运行环境信息。"
            "可通过 /proactive off 关闭主动模式。"
        )

        # Define all message templates in both languages
        msg_templates = {
            "en": {
                "enabled": (
                    "**Proactive Mode Enabled**\n\n"
                    "- Idle time: {minutes} minutes\n"
                    "- Status: {result}\n"
                    "- Proactive messages will be sent after "
                    "{minutes} minutes of inactivity\n\n{warning}"
                ),
                "disabled": (
                    "**Proactive Mode Disabled**\n\n"
                    "- Proactive monitoring has been stopped\n"
                    "- No more proactive messages will be sent"
                ),
                "error_en": ("**Error Enabling Proactive Mode**\n-{error}"),
                "error_dis": ("**Error Disabling Proactive Mode**\n- {error}"),
                "error_args": (
                    "**Error Enabling Proactive Mode**\n\n"
                    "- {error}"
                    "- Usage: /proactive [minutes|on|off]\n"
                    "- Examples:\n"
                    "  • /proactive (default 30 minutes)\n"
                    "  • /proactive 45 (45 minutes idle time)\n"
                    "  • /proactive on (default 30 minutes)\n"
                    "  • /proactive off (disable proactive mode)\n"
                ),
            },
            "zh": {
                "enabled": (
                    "**主动模式已启用**\n\n"
                    "- 空闲时间: {minutes} 分钟\n"
                    "- 状态: {result}\n"
                    "- 将在 {minutes} 分钟不活动后发送主动消息\n\n{warning}"
                ),
                "disabled": ("**主动模式已停用**\n" "- 不再发送主动消息"),
                "error_en": ("**启用主动模式时出错**\n\n-{error}"),
                "error_dis": ("**禁用主动模式时出错**\n\n- {error}"),
                "error_args": (
                    "**启用主动模式时出错**\n\n"
                    "- {error}"
                    "- 使用方法: /proactive [分钟数|on|off]\n"
                    "- 示例:\n"
                    "  • /proactive (默认30分钟)\n"
                    "  • /proactive 45 (45分钟空闲时间)\n"
                    "  • /proactive on (默认30分钟)\n"
                    "  • /proactive off (禁用主动模式)\n"
                ),
            },
        }

        # Select messages and warning based on agent language
        lang_key = "zh" if agent_lang.lower() == "zh" else "en"
        msgs = msg_templates[lang_key]
        selected_warning = warning_zh if lang_key == "zh" else warning_en

        if not args or args == "on":
            try:
                workspace = getattr(self._prompt_context, "workspace", None)
                result = enable_proactive_for_session(
                    self.agent_name,
                    30,
                    workspace=workspace,
                )
                return await self._make_system_msg(
                    msgs["enabled"].format(
                        minutes=30,
                        result=result,
                        warning=selected_warning,
                    ),
                )
            except Exception as e:
                return await self._make_system_msg(
                    msgs["error_en"].format(error=str(e)),
                )

        elif args == "off":
            try:
                from .memory import disable_proactive_for_session

                result = await disable_proactive_for_session(
                    self.agent_name,
                )
                return await self._make_system_msg(
                    msgs["disabled"],
                )
            except Exception as e:
                return await self._make_system_msg(
                    msgs["error_dis"].format(error=str(e)),
                )
        else:
            try:
                minutes = int(args)
                if minutes <= 0:
                    raise ValueError("Minutes must be a positive integer")

                workspace = getattr(self._prompt_context, "workspace", None)
                result = enable_proactive_for_session(
                    self.agent_name,
                    minutes,
                    workspace=workspace,
                )
                return await self._make_system_msg(
                    msgs["enabled"].format(
                        minutes=minutes,
                        result=result,
                        warning=selected_warning,
                    ),
                )
            except Exception as e:
                return await self._make_system_msg(
                    msgs["error_args"].format(error=str(e)),
                )
