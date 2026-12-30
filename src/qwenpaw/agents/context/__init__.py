# -*- coding: utf-8 -*-
"""Pluggable context-management strategies.

The default agent behavior is AgentScope-native compression; injecting a
:class:`ContextManager` replaces it. The only built-in alternative today is the
*scroll* strategy (session-owned recall projection + an eviction index + a
sandboxed ``recall_history_python`` recall REPL), selected via
``LightContextConfig.strategy == "scroll"``.

:func:`build_scroll_components` is the single entry point the builder calls; it
returns ``None`` for any non-scroll strategy, so the feature is fully opt-in.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .base import ContextManager

if TYPE_CHECKING:
    from .scroll.history import HistoryStore

logger = logging.getLogger(__name__)

__all__ = [
    "ContextManager",
    "ScrollComponents",
    "build_scroll_components",
    "scroll_unsandboxed_allowed",
]

# Deployment-layer gate for the unsandboxed-recall escape hatch. Only an
# operator who can set process env vars may flip this on — never an agent.json
# / API payload. See scroll_unsandboxed_allowed.
_UNSANDBOXED_ENV = "QWENPAW_ALLOW_UNSANDBOXED_RECALL"
_TRUTHY = {"1", "true", "yes", "on"}


def scroll_unsandboxed_allowed(scroll_config: Any) -> bool:
    """Whether scroll's recall REPL may run WITHOUT a sandbox.

    SECURITY: running recall unsandboxed executes model-authored Python as the
    agent user with zero isolation. In a multi-tenant deployment an untrusted
    ``agent.json`` / API payload must never be able to turn the sandbox off on
    its own — that would be a privilege-escalation path. So this escape hatch
    is gated by the deployment-layer ``QWENPAW_ALLOW_UNSANDBOXED_RECALL`` env
    var; the per-agent ``scroll_config.allow_unsandboxed`` flag is honored ONLY
    when that env var also grants it. Default-deny: if either is missing,
    recall stays sandboxed (or, with no sandbox available, refuses to run).
    """
    if os.environ.get(_UNSANDBOXED_ENV, "").strip().lower() not in _TRUTHY:
        return False
    return bool(getattr(scroll_config, "allow_unsandboxed", False))


# A very chatty conversation can still grow large. Warn when its database
# crosses this size. Process-level dedupe avoids repeated warnings.
_DB_SIZE_WARN_BYTES = 1 * 1024**3  # 1 GiB
_DB_SIZE_WARNED: set[str] = set()


@dataclass
class ScrollComponents:
    """The pieces the builder wires when the scroll strategy is active."""

    context_manager: Any  # ScrollContextManager (delegated agent hooks)
    repl_tool: Any  # raw recall_history_python fn w/ a ``_tool_descriptor``
    recall_tool: Any  # raw structured recall_history fn (in-process, no
    # sandbox) — the front door for expand/search/recall_tool lookups


def _warn_db_size(db_path: Path) -> None:
    """Warn once when a conversation database exceeds the size threshold.

    Sums the main db and its ``-wal`` sidecar (the bulk of uncommitted growth).
    Log-only and best-effort: a stat failure must never block wiring.
    """
    key = str(db_path)
    if key in _DB_SIZE_WARNED:
        return
    try:
        total = db_path.stat().st_size
        wal = db_path.with_name(db_path.name + "-wal")
        if wal.exists():
            total += wal.stat().st_size
    except OSError:
        return
    if total < _DB_SIZE_WARN_BYTES:
        return
    _DB_SIZE_WARNED.add(key)
    logger.warning(
        "scroll history at %s is %.1f GiB. Rows older than "
        "history_retention_days (default 30) auto-purge in the background "
        "and on teardown; if you set history_retention_days=0 the store keeps "
        "everything and grows without bound. Lower the retention window to "
        "trim it.",
        db_path,
        total / 1024**3,
    )


def create_scroll_history(db_path: Path) -> HistoryStore:
    """Open a conversation history store, preserving size notices."""
    from .scroll.history import HistoryStore

    _warn_db_size(db_path)
    return HistoryStore(db_path)


def build_scroll_components(
    *,
    agent_config: Any,
    workspace_dir: Any,
    model: Any,
    session_id: str,
    user_id: str = "",
    channel: str = "",
    context_generation: int = 0,
    ephemeral: bool = False,
    agent_id: str | None = None,
    offloader: Any = None,
    history_store: HistoryStore | None = None,
    read_chat_record: Any = None,
) -> ScrollComponents | None:
    """Construct the scroll strategy's components, or ``None`` if not selected.

    Returns ``None`` when ``strategy != "scroll"`` or no workspace is
    available, leaving the agent on its native context management.
    An injected ``history_store`` remains owned by its caller, including
    when component construction fails. Standalone callers get an owned store.
    """
    try:
        lcc = agent_config.running.light_context_config
    except Exception:
        logger.info("scroll: no light_context_config; staying native")
        return None
    strategy = getattr(lcc, "strategy", "native")
    if strategy != "scroll" or not workspace_dir:
        logger.info(
            "scroll: NOT wiring (strategy=%r, workspace_dir=%r) — native",
            strategy,
            workspace_dir,
        )
        return None
    _ = model  # Kept for builder API compatibility.
    logger.info(
        "scroll: wiring components (workspace_dir=%s, session_id=%s)",
        workspace_dir,
        session_id,
    )

    # Everything below is guarded: if any scroll dependency is unsatisfied
    # (a lazy import fails, e.g. a missing package or a broken submodule) or a
    # component can't be constructed, we log and return ``None`` so the agent
    # silently falls back to native context management instead of failing to
    # build. Native keeps full history in-context, so degrading is always safe.
    history = None
    manager = None
    owns_history = True
    try:
        # Imported lazily so the native path never pays for the scroll
        # machinery — and so a missing scroll dependency degrades to native
        # here rather than breaking import of this module.
        from .scroll.manager import ScrollContextManager
        from .scroll.recall_tool import RecallLoopGuard, make_recall_history
        from .scroll.repl import make_recall_history_python

        sc = lcc.scroll_config
        trc = lcc.tool_result_pruning_config
        from ...app.chats.transcript_catalog import (
            resolve_session_database_path,
        )

        if ephemeral:
            # Temporary runs retain legacy Recall without a session DB.
            db_path = Path(workspace_dir) / sc.db_filename
        else:
            db_path = resolve_session_database_path(
                workspace_dir,
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
        if db_path is None:
            raise FileNotFoundError(
                "conversation database is not ready for recall",
            )
        if (
            history_store is not None
            and history_store.path.resolve() == db_path.resolve()
        ):
            if not history_store.matches_path(db_path):
                raise RuntimeError("Session history store no longer matches")
            history = history_store
            owns_history = False
        else:
            history = create_scroll_history(db_path)
        recall_loop_guard = RecallLoopGuard()
        scratch_root = str(Path(workspace_dir) / ".scroll")

        history_session_id = (
            session_id
            if context_generation <= 0
            else f"{session_id}\x1fcontext:{context_generation}"
        )
        manager = ScrollContextManager(
            history=history,
            owns_history=owns_history,
            session_id=history_session_id,
            archive_session_id=session_id,
            agent_id=agent_id,
            # Legacy dialog archive is opt-in; only hand the manager an
            # offloader when configured, so by default scroll writes nothing
            # to dialog/.
            offloader=(
                offloader if getattr(sc, "offload_dialog", False) else None
            ),
            recall_loop_guard=recall_loop_guard,
            summary_model=sc.summary_model,
            summary_fallback_to_conversation=sc.summary_fallback_to_conversation,
            summary_timeout_seconds=sc.summary_timeout_seconds,
        )
        tool = make_recall_history_python(
            history_db_path=str(history.path),
            session_id=history_session_id,
            agent_id=agent_id,
            scratch_root=scratch_root,
            timeout_s=sc.repl_timeout_s,
            allow_unsandboxed=scroll_unsandboxed_allowed(sc),
            on_database_error=history.note_database_error,
        )
        # Structured front door for the common recall ops (expand / search /
        # recall_tool): in-process bound queries, no sandbox, no approval —
        # so fold stubs and the eviction index stay readable even when the
        # sandboxed REPL is unavailable.
        recall = make_recall_history(
            history_db_path=str(history.path),
            session_id=history_session_id,
            agent_id=agent_id,
            loop_guard=recall_loop_guard,
            page_max_bytes=trc.pruning_recent_msg_max_bytes,
            on_database_error=history.note_database_error,
            read_chat_record=read_chat_record,
        )
        return ScrollComponents(
            context_manager=manager,
            repl_tool=tool,
            recall_tool=recall,
        )
    except Exception:  # noqa: BLE001 - any scroll failure degrades to native
        if manager is not None or (history is not None and owns_history):
            try:
                if manager is not None:
                    manager.close()
                elif history is not None:
                    history.close()
            except Exception:  # noqa: BLE001 - preserve fallback behavior
                logger.debug(
                    "scroll: failed to close history after wiring failure",
                    exc_info=True,
                )
        logger.warning(
            "scroll: failed to wire components — falling back to native "
            "context management",
            exc_info=True,
        )
        return None
