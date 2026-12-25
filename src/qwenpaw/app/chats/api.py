# -*- coding: utf-8 -*-
"""Chat management API."""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import Annotated, Literal, Optional, get_args
from uuid import uuid4
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    HTTPException,
    Query,
    Request,
)
from pydantic import BaseModel, ConfigDict, Field

from ...config.config import agent_backend_settings
from ...plugins.errors import SDKError
from ...plugins.harnesses import (
    HarnessApprovalMode,
    HarnessEvent,
    HarnessOperationNotSupportedError,
)
from ...runtime.backends.approval import (
    NATIVE_PRESETS,
    Approval,
    ApprovalChanged,
    chat_approval,
    preview_switch,
)
from ...runtime.backends.execution import HarnessResumeError
from ...plugins.registry import PluginRegistry
from ..task_tracker import RunUnavailableError
from .session import DatabaseSession, LegacyConversationSnapshot
from .provider_migration import recover_qoder_boundaries
from .manager import ChatManager, MAX_BATCH_SIZE
from .models import (
    session_storage_identity,
    BatchArchiveResult,
    ChatGroup,
    ChatGroupCreate,
    ChatGroupOrderUpdate,
    ChatGroupUpdate,
    ChatSpec,
    ChatUpdate,
    ChatHistory,
    ChatContextState,
    ChatHistoryMetadata,
    ChatMessagePage,
    ChatUserMessage,
    ChatUserMessagePage,
)
from .history_store import (
    ConversationHistoryError,
    ConversationHistoryPage,
    TranscriptHistoryStore,
)
from .transcript_paging import TranscriptPageBudgetError
from .utils import session_state_to_messages
from .resolver import (
    ChatResolution,
    find_chat_matches,
    is_app_owned_chat as _is_app_owned_chat,
)
from ...config.utils import load_config
from ...constant import QWENPAW_CLIENT_MESSAGE_ID_KEY
from ...utils.io_utils import run_async_to_completion, run_sync_io
from ...services.project_directory import (
    agent_project_dirs_from_config,
    normalize_dir_entry,
    resolve_effective_project_dirs,
    session_project_dirs_raw_from_meta,
)
from ...providers.thinking import ThinkingPreference
from ...schemas import Message, Role, TextContent
from ...services.session_thinking import (
    session_model,
    thinking_view,
)
from ...config.config import ModelSlotConfig
from ...checkpoints.runtime import RUNTIME as CHECKPOINT_RUNTIME

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/chats", tags=["chats"])


def _history_metadata(page: ConversationHistoryPage) -> ChatHistoryMetadata:
    return ChatHistoryMetadata(
        has_more=page.has_more,
        next_before=page.next_before,
        snapshot=page.snapshot,
    )


def _history_store(workspace):
    store = getattr(workspace, "history_store", None)
    if store is not None:
        return store
    transcript = getattr(workspace, "transcript_store", None)
    if transcript is None:
        return None
    return TranscriptHistoryStore(transcript)


def _legacy_needs_page(messages, limit, max_bytes, max_content_blocks):
    """Keep an unprojected legacy snapshot within the same page budgets."""
    turns = blocks = size = 0
    for message in messages:
        turns += message.role == "user"
        blocks += max(1, len(message.content))
        size += len(message.model_dump_json().encode("utf-8"))
        if (
            turns > limit
            or blocks > max_content_blocks
            or size > max_bytes - 1024
        ):
            return True
    return False


async def _ensure_history_migrated(workspace, chat: ChatSpec) -> None:
    """Join recovery before exposing a disposable failed import."""
    session = getattr(workspace, "session", None)
    transcript = getattr(workspace, "transcript_store", None)
    if session is not None and transcript is not None:
        identity = {
            "session_id": chat.session_id,
            "user_id": chat.user_id,
            "channel": chat.channel,
        }
        if await asyncio.to_thread(
            transcript.has_incomplete_legacy_migration,
            **identity,
        ):
            await session.ensure_legacy_migrated(**identity)


async def _read_history_page(
    workspace,
    chat: ChatSpec,
    *,
    before: str | None = None,
    after_message_id: str | None = None,
    before_message_id: str | None = None,
    limit: int = 5,
    max_bytes: int = 2 * 1024 * 1024,
    max_content_blocks: int = 40,
) -> ConversationHistoryPage | None:
    """Read one history page without blocking the event loop."""
    store = _history_store(workspace)
    if store is None:
        return None
    await _ensure_history_migrated(workspace, chat)
    options = dict(
        session_id=chat.session_id,
        user_id=chat.user_id,
        channel=chat.channel,
        before=before,
        **({"after_message_id": after_message_id} if after_message_id else {}),
        **(
            {"before_message_id": before_message_id}
            if before_message_id
            else {}
        ),
        limit=limit,
        max_bytes=max_bytes,
        max_content_blocks=max_content_blocks,
    )
    try:
        page = await asyncio.to_thread(store.get_page, **options)
        if page is None:
            snapshot = await _read_workspace_legacy_snapshot(workspace, chat)
            if snapshot is not None and _legacy_needs_page(
                snapshot.messages,
                limit,
                max_bytes,
                max_content_blocks,
            ):
                await workspace.session.start_legacy_migration(
                    session_id=chat.session_id,
                    user_id=chat.user_id,
                    channel=chat.channel,
                    snapshot=snapshot,
                    wait_for_projection=True,
                )
                return await asyncio.to_thread(store.get_page, **options)
        return page
    except ConversationHistoryError:
        logger.warning(
            "Failed to read conversation history for session %s",
            chat.session_id,
            exc_info=True,
        )
        raise HTTPException(503, "Conversation history unavailable")


async def _read_user_message_page(
    workspace,
    chat: ChatSpec,
    *,
    before: str | None = None,
    limit: int = 200,
):
    """Read one user-message index page without blocking the event loop."""
    store = _history_store(workspace)
    if store is None:
        return None
    await _ensure_history_migrated(workspace, chat)
    try:
        return await asyncio.to_thread(
            store.get_user_message_page,
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel=chat.channel,
            before=before,
            limit=limit,
        )
    except ConversationHistoryError:
        logger.warning(
            "Failed to read user-message index for session %s",
            chat.session_id,
            exc_info=True,
        )
        raise HTTPException(503, "Conversation history unavailable")


async def _read_context_state(
    session: DatabaseSession,
    chat: ChatSpec,
) -> ChatContextState | None:
    """Read current context state independently from historical messages."""
    getter = getattr(session, "get_current_usage", None)
    if getter is None:
        return None
    try:
        generation, usage = await getter(
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel=chat.channel,
        )
        return ChatContextState(generation=generation, usage=usage)
    except Exception:
        logger.warning(
            "Failed to read context state for session %s",
            chat.session_id,
            exc_info=True,
        )
        return None


async def _read_legacy_snapshot(
    session: DatabaseSession,
    chat: ChatSpec,
) -> LegacyConversationSnapshot | None:
    """Read legacy JSON and start its shared background migration."""
    snapshot = await session.get_legacy_snapshot(
        session_id=chat.session_id,
        user_id=chat.user_id,
        channel=chat.channel,
    )
    if snapshot is not None:
        await session.start_legacy_migration(
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel=chat.channel,
            snapshot=snapshot,
        )
    return snapshot


async def _read_workspace_legacy_snapshot(workspace, chat: ChatSpec):
    """Read a legacy snapshot through the workspace session service."""
    session = getattr(workspace, "session", None)
    if session is None:
        return None
    return await _read_legacy_snapshot(session, chat)


def _legacy_message_text(message: Message) -> str:
    """Return the complete textual content of one legacy message."""
    return "\n".join(
        part.text
        for part in message.content
        if isinstance(part, TextContent) and part.text
    )


def _legacy_user_messages(messages: list[Message]) -> list[ChatUserMessage]:
    """Build navigation entries directly from legacy messages."""
    items = []
    for message in messages:
        if message.role != Role.USER:
            continue
        text = _legacy_message_text(message)
        metadata = message.metadata or {}
        client_id = metadata.get(QWENPAW_CLIENT_MESSAGE_ID_KEY)
        nested = metadata.get("metadata")
        if not client_id and isinstance(nested, dict):
            client_id = nested.get(QWENPAW_CLIENT_MESSAGE_ID_KEY)
        items.append(
            ChatUserMessage(
                message_id=message.id,
                client_message_id=str(client_id) if client_id else None,
                preview=" ".join(text.split())[:160],
                created_at=str(metadata.get("timestamp") or ""),
                anchor="",
            ),
        )
    return items


async def _delete_chat_data(
    workspace,
    chats: list[ChatSpec],
    *,
    delete_transcripts: bool = True,
    manager=None,
) -> None:
    """Delete transcript, snapshot, and checkpoint data for chats."""
    store = getattr(workspace, "transcript_store", None)
    session = getattr(workspace, "session", None)
    try:
        await CHECKPOINT_RUNTIME.delete_session_checkpoints(
            workspace,
            [(chat.session_id, chat.user_id, chat.channel) for chat in chats],
        )
        if session is not None:
            for chat in chats:
                channels = tuple(
                    target.channel
                    for target in chats
                    if target.session_id == chat.session_id
                    and target.user_id == chat.user_id
                )
                options = (
                    {"deleting_channels": channels}
                    if len(channels) > 1
                    else {}
                )
                await session.delete_session_state(
                    chat.session_id,
                    chat.user_id,
                    chat.channel,
                    **options,
                )
        if store is not None and delete_transcripts:
            for chat in chats:
                await asyncio.to_thread(
                    store.delete_session,
                    chat.session_id,
                    chat.user_id,
                    chat.channel,
                )
        cleanup_targets = getattr(
            manager,
            "cleanup_deleted_chat_targets",
            None,
        )
        if cleanup_targets is not None:
            await cleanup_targets(
                {
                    (chat.session_id, chat.user_id, chat.channel)
                    for chat in chats
                },
            )

    except Exception as exc:
        logger.error("Failed to delete chat persistence", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Failed to delete chat persistence",
        ) from exc


async def _delete_chats(workspace, mgr, chat_ids: list[str]) -> bool:
    """Delete chats with a reversible transcript commit boundary."""
    try:
        async with workspace.task_tracker.prevent_new_runs(chat_ids):
            catalog = await mgr.list_chats(archived=None)
            targets = [chat for chat in catalog if chat.id in chat_ids]
            for chat_id in chat_ids:
                await workspace.task_tracker.request_stop(chat_id)
            data_targets = _unshared_chat_data_targets(targets, catalog)
            identities = [
                (chat.session_id, chat.user_id, chat.channel)
                for chat in data_targets
            ]
            async with workspace.task_tracker.stop_session_writers(identities):

                async def complete_delete() -> bool:
                    store = getattr(workspace, "transcript_store", None)
                    staged = []
                    operation_id = None
                    try:
                        if store is not None:
                            operation_id = await run_sync_io(
                                store.begin_deletion_operation,
                                chat_ids,
                                [
                                    {
                                        "session_id": chat.session_id,
                                        "user_id": chat.user_id,
                                        "channel": chat.channel,
                                    }
                                    for chat in data_targets
                                ],
                            )
                            wait_for_migration = getattr(
                                getattr(workspace, "session", None),
                                "wait_for_legacy_migration",
                                None,
                            )
                            if wait_for_migration is not None:
                                for chat in data_targets:
                                    await wait_for_migration(
                                        session_id=chat.session_id,
                                        user_id=chat.user_id,
                                        channel=chat.channel,
                                    )
                            for chat in data_targets:
                                deletion = await run_sync_io(
                                    store.stage_session_deletion,
                                    chat.session_id,
                                    chat.user_id,
                                    chat.channel,
                                )
                                if deletion is not None:
                                    staged.append(deletion)
                        try:
                            deleted = await mgr.delete_chats(
                                chat_ids=chat_ids,
                            )
                        except Exception:
                            remaining = {
                                chat.id
                                for chat in await mgr.list_chats(
                                    archived=None,
                                )
                            }
                            target_ids = {chat.id for chat in targets}
                            if not target_ids or target_ids & remaining:
                                raise
                            deleted = True
                            logger.warning(
                                "Chat mapping committed before cleanup failed",
                                exc_info=True,
                            )
                        if not deleted:
                            for deletion in reversed(staged):
                                await run_sync_io(
                                    store.restore_staged_session_deletion,
                                    deletion,
                                )
                            if operation_id is not None:
                                try:
                                    await run_sync_io(
                                        store.finish_deletion_operation,
                                        operation_id,
                                    )
                                except Exception:
                                    logger.error(
                                        "Deletion rollback owner cleanup "
                                        "failed",
                                        exc_info=True,
                                    )
                            return False
                    except Exception as exc:
                        for deletion in reversed(staged):
                            await run_sync_io(
                                store.restore_staged_session_deletion,
                                deletion,
                            )
                        if operation_id is not None:
                            try:
                                await run_sync_io(
                                    store.finish_deletion_operation,
                                    operation_id,
                                )
                            except Exception:
                                logger.error(
                                    "Deletion rollback owner cleanup failed",
                                    exc_info=True,
                                )
                        logger.error(
                            "Chat deletion did not commit",
                            exc_info=True,
                        )
                        raise HTTPException(
                            500,
                            "Delete failed; please retry",
                        ) from exc

                    if operation_id is not None:
                        try:
                            await run_sync_io(
                                store.mark_deletion_mapping_deleted,
                                operation_id,
                            )
                        except Exception:
                            logger.error(
                                "Committed chat deletion phase update failed",
                                exc_info=True,
                            )
                    cleanup_pending = False
                    for deletion in staged:
                        try:
                            cleanup_complete = await run_sync_io(
                                store.commit_staged_session_deletion,
                                deletion,
                            )
                            if not cleanup_complete:
                                cleanup_pending = True
                        except Exception:
                            cleanup_pending = True
                            logger.error(
                                "Committed chat deletion left staged data",
                                exc_info=True,
                            )
                    if data_targets:
                        try:
                            await _delete_chat_data(
                                workspace,
                                data_targets,
                                delete_transcripts=False,
                                manager=mgr,
                            )
                        except HTTPException as exc:
                            cleanup_pending = True
                            logger.error(
                                "Committed chat deletion needs cleanup retry",
                                exc_info=True,
                            )
                            if operation_id is not None:
                                try:
                                    await run_sync_io(
                                        store.record_deletion_cleanup_failure,
                                        operation_id,
                                        str(exc.detail),
                                    )
                                except Exception:
                                    logger.error(
                                        "Deletion cleanup diagnostic update "
                                        "failed",
                                        exc_info=True,
                                    )
                    if operation_id is not None and not cleanup_pending:
                        try:
                            await run_sync_io(
                                store.finish_deletion_operation,
                                operation_id,
                            )
                        except Exception:
                            logger.error(
                                "Deletion owner cleanup failed",
                                exc_info=True,
                            )
                    return True

                return await run_async_to_completion(complete_delete())
    except RunUnavailableError as exc:
        raise HTTPException(409, str(exc)) from exc


async def recover_pending_deletions(workspace, chat_id=None) -> None:
    """Drain cleanup before cancellation can release writer protection."""
    await run_async_to_completion(
        _recover_pending_deletions(workspace, chat_id),
    )


async def _recover_pending_deletions(workspace, chat_id) -> None:
    """Retry committed cleanup, or recover prepared owners at startup."""
    store = getattr(workspace, "transcript_store", None)
    manager = getattr(workspace, "chat_manager", None)
    if store is None or manager is None:
        return
    operations = await run_sync_io(store.pending_deletion_operations)
    if not operations:
        return
    active_ids = {chat.id for chat in await manager.list_chats(archived=None)}
    for operation in operations:
        operation_id = operation["operation_id"]
        chat_ids = set(operation["chat_ids"])
        if chat_id is not None and chat_id not in chat_ids:
            continue
        if operation["phase"] == "prepared" and chat_ids & active_ids:
            if chat_id is None:
                await run_sync_io(
                    store.finish_deletion_operation,
                    operation_id,
                )
            continue
        if chat_ids & active_ids:
            logger.error(
                "Pending deletion %s conflicts with active chat mappings",
                operation_id,
            )
            continue
        targets = [
            ChatSpec(
                **{
                    key: value
                    for key, value in target.items()
                    if key != "storage_id"
                },
            )
            for target in operation["targets"]
        ]
        try:
            identities = [
                (chat.session_id, chat.user_id, chat.channel)
                for chat in targets
            ]
            async with workspace.task_tracker.stop_session_writers(identities):
                for target in operation["targets"]:
                    await run_sync_io(store.cleanup_deletion_target, target)
                if targets:
                    await _delete_chat_data(
                        workspace,
                        targets,
                        delete_transcripts=False,
                        manager=manager,
                    )
                await run_sync_io(
                    store.finish_deletion_operation,
                    operation_id,
                )
        except Exception as exc:
            await run_sync_io(
                store.record_deletion_cleanup_failure,
                operation_id,
                str(exc),
            )
            continue


async def recover_pending_forks(workspace) -> None:
    """Recover native forks only while no request owns a live fork."""
    async with workspace.task_tracker.native_fork_lock:
        await run_async_to_completion(_recover_pending_forks(workspace))


async def _recover_pending_forks(workspace, child_chat_id=None) -> None:
    """Register provider-bound forks that survived a local write failure."""
    store = getattr(workspace, "transcript_store", None)
    manager = getattr(workspace, "chat_manager", None)
    if store is None or manager is None:
        return
    pending_forks = await run_sync_io(store.pending_forks)
    for pending in pending_forks:
        if child_chat_id is not None and (
            pending["child_chat_id"] != child_chat_id
        ):
            continue
        chat = ChatSpec.model_validate(pending["chat"])
        if pending["phase"] == "local_ready":
            await run_sync_io(
                store.delete_session,
                chat.session_id,
                chat.user_id,
                chat.channel,
            )
            await run_sync_io(
                store.finish_pending_fork,
                pending["child_chat_id"],
            )
            continue
        if pending["phase"] == "provider_calling":
            state = await run_sync_io(
                store.read_provider_state,
                session_id=chat.session_id,
                user_id=chat.user_id,
                channel=chat.channel,
            )
            binding = state.get("binding")
            if (
                isinstance(binding, dict)
                and binding.get(
                    "provider",
                )
                == pending["provider"]
            ):
                external_id = str(binding.get("external_session_id") or "")
                if external_id:
                    await run_sync_io(
                        store.mark_pending_fork_bound,
                        pending["child_chat_id"],
                        external_id,
                    )
                    pending = {
                        **pending,
                        "phase": "provider_bound",
                        "external_id": external_id,
                    }
        if pending["phase"] != "provider_bound":
            logger.error(
                "Native fork %s is pending at ambiguous phase %s",
                pending["child_chat_id"],
                pending["phase"],
            )
            continue
        external_id = str(pending["external_id"] or "")
        state = await run_sync_io(
            store.read_provider_state,
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel=chat.channel,
        )
        binding = state.get("binding")
        if not (
            isinstance(binding, dict)
            and binding.get("provider") == pending["provider"]
            and binding.get("external_session_id") == external_id
        ):
            await run_sync_io(
                store.record_provider_fact,
                session_id=chat.session_id,
                user_id=chat.user_id,
                channel=chat.channel,
                kind="session_bound",
                data={
                    "provider": pending["provider"],
                    "external_session_id": external_id,
                },
            )
        existing = await manager.get_chat(chat.id)
        if existing is None:
            try:
                await manager.create_chat(chat)
            except Exception:
                logger.error(
                    "Pending native fork %s could not be registered",
                    pending["child_chat_id"],
                    exc_info=True,
                )
                continue
        elif session_storage_identity(
            existing.session_id,
            existing.user_id,
            existing.channel,
        ) != session_storage_identity(
            chat.session_id,
            chat.user_id,
            chat.channel,
        ):
            logger.error(
                "Pending native fork %s conflicts with an existing chat",
                pending["child_chat_id"],
            )
            continue
        await run_sync_io(
            store.finish_pending_fork,
            pending["child_chat_id"],
        )


def _unshared_chat_data_targets(
    targets: list[ChatSpec],
    catalog: list[ChatSpec],
) -> list[ChatSpec]:
    """Return sessions whose every chat mapping is being deleted."""
    target_ids = {chat.id for chat in targets}
    retained_sessions = {
        session_storage_identity(
            chat.session_id,
            chat.user_id,
            chat.channel,
        )
        for chat in catalog
        if chat.id not in target_ids
    }
    result: list[ChatSpec] = []
    seen: set[tuple[str, str, str]] = set()
    for chat in targets:
        identity = session_storage_identity(
            chat.session_id,
            chat.user_id,
            chat.channel,
        )
        if identity in retained_sessions or identity in seen:
            continue
        seen.add(identity)
        result.append(chat)
    return result


async def get_workspace(request: Request):
    """Get the workspace for the active agent."""
    from ..agent_context import get_agent_for_request

    return await get_agent_for_request(request)


async def get_chat_manager(
    request: Request,
) -> ChatManager:
    """Get the chat manager for the active agent.

    Args:
        request: FastAPI request object

    Returns:
        ChatManager instance for the specified agent

    Raises:
        HTTPException: If manager is not initialized
    """
    workspace = await get_workspace(request)
    return workspace.chat_manager


async def get_session(
    request: Request,
) -> DatabaseSession:
    """Get the session for the active agent.

    Args:
        request: FastAPI request object

    Returns:
        DatabaseSession instance for the specified agent

    Raises:
        HTTPException: If session is not initialized
    """
    workspace = await get_workspace(request)
    return workspace.session


class ProjectDirectoryUpdate(BaseModel):
    """Controlled Session project directory update."""

    project_dir: str


class ChatStatusResponse(BaseModel):
    """Lightweight TaskTracker status for one chat."""

    status: Literal["idle", "running"]


class ChatForkRequest(BaseModel):
    """Completed turn selected as a new conversation boundary."""

    model_config = ConfigDict(extra="forbid")

    turn_id: str = Field(..., min_length=1)


class ProjectDirEntryPayload(BaseModel):
    """One project-directory entry as sent by the client."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        ...,
        min_length=1,
        description="Absolute path to a project directory",
    )
    label: Optional[str] = Field(
        default=None,
        max_length=50,
        description="Optional note describing what this directory is for",
    )


class ProjectDirsRequest(BaseModel):
    """Payload for setting a chat's project-directory list override.

    The list is ordered: the first entry becomes the PRIMARY project
    directory. The payload is the whole desired list — add, remove and
    make-primary are all expressed as list transforms followed by one
    PUT.
    """

    model_config = ConfigDict(extra="forbid")

    project_dirs: list[ProjectDirEntryPayload] = Field(
        ...,
        min_length=1,
        max_length=10,
        description="Full ordered list, primary first",
    )


class ProjectDirEntryView(BaseModel):
    """One effective project-directory entry for the UI."""

    path: str = Field(description="Directory path")
    label: Optional[str] = Field(
        default=None,
        description="Display name for this directory, when one was set",
    )
    exists: bool = Field(
        description=(
            "Whether the path exists. False is surfaced rather than "
            "silently corrected so the UI can flag it as unavailable."
        ),
    )
    nested_with: Optional[str] = Field(
        default=None,
        description=(
            "Path of the nearest ancestor root when this entry is "
            "nested inside another bound root (informational; the "
            "entry stays fully usable)."
        ),
    )
    is_workspace: bool = Field(
        default=False,
        description=(
            "Whether this entry is the agent's own workspace directory. "
            "Decided here by filesystem identity, because the client "
            "cannot: comparing the two paths as text splits one directory "
            "into two roots on a case-sensitive volume and merges two "
            "distinct ones on a folding volume. The Files switcher "
            "collapses such an entry onto its own 'workspace' root rather "
            "than giving it a second one with its own editor tabs."
        ),
    )


class ProjectDirsResponse(BaseModel):
    """Effective project-directory list for a chat, plus provenance."""

    project_dirs: list[ProjectDirEntryView] = Field(
        description=(
            "Effective list, primary first. Empty when nothing is "
            "configured (tools then fall back to the agent workspace; "
            "the workspace path itself is deliberately not listed)."
        ),
    )
    source: str = Field(
        description=(
            "Provenance of the list: 'session' (this chat overrides), "
            "'agent' (agent default), or 'workspace_fallback' (nothing "
            "configured)"
        ),
    )
    agent_project_dir: Optional[str] = Field(
        default=None,
        description=(
            "The agent-level default directory (single value), for "
            "showing inheritance"
        ),
    )


async def _project_directory_response(chat: ChatSpec, workspace) -> dict:
    """Build the effective Session project directory response."""
    from ...config.config import load_agent_config

    def _build() -> dict:
        try:
            config = load_agent_config(workspace.agent_id)
            agent_dir = config.project_dir
            agent_dirs = agent_project_dirs_from_config(config)
        except Exception:
            agent_dir, agent_dirs = None, []
        resolved = resolve_effective_project_dirs(
            workspace.workspace_dir,
            agent_project_dir=agent_dir,
            agent_project_dirs=agent_dirs,
            session_project_dirs=session_project_dirs_raw_from_meta(chat.meta),
        )
        project_dir = resolved.primary_path
        return {
            "project_dir": str(project_dir),
            "source": resolved.source,
            "agent_project_dir": agent_dir,
            "exists": project_dir.is_dir(),
        }

    return await asyncio.to_thread(_build)


async def _project_dirs_response(chat: ChatSpec, workspace) -> dict:
    """Build the effective Session project-directory list response."""
    from ...config.config import load_agent_config
    from ...services.project_directory import (
        nested_root_pairs,
    )

    def _build() -> dict:
        try:
            agent_config = load_agent_config(workspace.agent_id)
            agent_dir = agent_config.project_dir
            agent_dirs = agent_project_dirs_from_config(agent_config)
        except Exception:
            agent_dir, agent_dirs = None, []

        resolved = resolve_effective_project_dirs(
            workspace.workspace_dir,
            agent_project_dir=agent_dir,
            agent_project_dirs=agent_dirs,
            session_project_dirs=session_project_dirs_raw_from_meta(chat.meta),
        )
        # Nearest covering ancestor per entry, for the UI hint. Fed the
        # already-resolved paths so the nesting check does not resolve()
        # every entry a second time.
        nearest: dict[int, str] = {}
        for child_idx, anc_idx in nested_root_pairs(
            [entry.path for entry in resolved.dirs],
        ):
            candidate = str(resolved.dirs[anc_idx].path)
            current = nearest.get(child_idx)
            if current is None or len(candidate) > len(current):
                nearest[child_idx] = candidate

        return {
            "project_dirs": [
                {
                    "path": str(entry.path),
                    "label": entry.label,
                    "exists": entry.exists,
                    "nested_with": nearest.get(index),
                    # Compared by key, not by path text: these are the same
                    # directory exactly when they reach the same entry.
                    "is_workspace": bool(entry.key)
                    and entry.key == resolved.workspace_key,
                }
                for index, entry in enumerate(resolved.dirs)
            ],
            "source": resolved.source,
            "agent_project_dir": agent_dir,
        }

    return await asyncio.to_thread(_build)


@router.get(f"/resolve", response_model=ChatResolution)
async def resolve_chat(
    chat_id: str = Query(..., min_length=1),
    current_agent_id: Optional[str] = Query(None),
):
    """Resolve a Console deep link using only persisted Chat metadata."""
    config = await run_sync_io(load_config)
    matches = await find_chat_matches(config, chat_id, current_agent_id)
    if not matches:
        raise HTTPException(404, f"Chat not found: {chat_id}")
    if len(matches) != 1:
        raise HTTPException(409, f"Chat reference is ambiguous: {chat_id}")
    return matches[0]


@router.get("", response_model=list[ChatSpec])
async def list_chats(
    user_id: Optional[str] = Query(None, description="Filter by user ID"),
    channel: Optional[str] = Query(None, description="Filter by channel"),
    archived: Optional[bool] = Query(
        None,
        description=(
            "Filter by archived status. "
            "false=active only, true=archived only, "
            "null/omit=all (default)"
        ),
    ),
    include_app_owned: bool = Query(
        True,
        description=(
            "Include PawApp-owned chats. Administrative and legacy callers "
            "keep the full catalog by default; the main Chat surface opts out."
        ),
    ),
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """List all chats with optional filters.

    When ``archived`` is omitted, returns all chats (both active and archived).
    Pass ``archived=false`` for active only,
    ``archived=true`` for archived only.
    """
    chats = await mgr.list_chats(
        user_id=user_id,
        channel=channel,
        archived=archived,
    )
    if not include_app_owned:
        chats = [chat for chat in chats if not _is_app_owned_chat(chat)]
    tracker = workspace.task_tracker
    result = []
    for spec in chats:
        status = await tracker.get_status(spec.id)
        result.append(spec.model_copy(update={"status": status}))
    return result


@router.post("", response_model=ChatSpec)
async def create_chat(
    request: ChatSpec,
    mgr: ChatManager = Depends(get_chat_manager),
):
    """Create a new chat.

    Server generates chat_id (UUID) automatically.

    Args:
        request: Chat creation request
        mgr: Chat manager dependency

    Returns:
        Created chat spec with UUID
    """
    chat_id = str(uuid4())
    spec = ChatSpec(
        id=chat_id,
        name=request.name,
        session_id=request.session_id,
        user_id=request.user_id,
        channel=request.channel,
        meta=request.meta,
        source=request.source,
        group_id=request.group_id,
        parent_session_id=request.parent_session_id,
        root_session_id=request.root_session_id,
    )
    try:
        return await mgr.create_chat(spec)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ChatSteerRequest(BaseModel):
    turn_id: str = Field(min_length=1, max_length=256)
    client_message_id: str = Field(min_length=1, max_length=128)
    content: list[dict] = Field(min_length=1, max_length=32)


def _history_steer_scope(workspace, chat: ChatSpec) -> str | None:
    """Bind receipt reads to this chat, including copied fork history."""
    if workspace.config.backend != "qwenpaw" or chat.channel != "console":
        return None
    identity = session_storage_identity(
        chat.session_id,
        chat.user_id,
        chat.channel,
    )
    return f"{workspace.agent_id}:{identity}"


async def _steer_chat(chat_id, mgr, workspace):
    chat = await mgr.get_chat(chat_id)
    if chat is None or _is_app_owned_chat(chat):
        raise HTTPException(404, "Chat not found")
    identity = dict(
        session_id=chat.session_id,
        user_id=chat.user_id,
        channel=chat.channel,
    )
    key = session_storage_identity(**identity)
    control = getattr(workspace, "steer_runs", {}).get(key)
    return identity, control


@router.get("/{chat_id}/steer")
async def get_chat_steer(
    chat_id: str,
    turn_id: str | None = None,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    identity, control = await _steer_chat(chat_id, mgr, workspace)
    try:
        receipts = await run_sync_io(
            workspace.transcript_store.list_steers,
            **identity,
            turn_id=turn_id or (control.turn_id if control else None),
            latest=True,
            include_messages=True,
        )
        # Recover only turns observed before a new invocation can start.
        control = getattr(workspace, "steer_runs", {}).get(
            session_storage_identity(**identity),
        )
        abandoned = {
            r["turn_id"]
            for r in receipts
            if r["status"] == "accepted"
            and (control is None or r["turn_id"] != control.turn_id)
        }
        for lost_turn in abandoned:
            await run_sync_io(
                workspace.transcript_store.fail_steers,
                **identity,
                turn_id=lost_turn,
                reason="invocation_lost",
            )
        if abandoned:
            receipts = await run_sync_io(
                workspace.transcript_store.list_steers,
                **identity,
                turn_id=turn_id or (control.turn_id if control else None),
                latest=True,
                include_messages=True,
            )
    except (KeyError, ValueError):
        receipts = []
    return {
        "scope": (
            f"{getattr(workspace, 'agent_id', '')}:"
            f"{session_storage_identity(**identity)}"
        ),
        "turn_id": control.turn_id if control else None,
        "needs_sync": bool(control)
        or any(receipt["status"] == "accepted" for receipt in receipts),
        "can_steer": bool(control and not control.unavailable),
        "reason": control.unavailable if control else "no_active_turn",
        "receipts": receipts,
    }


@router.post("/{chat_id}/steer")
async def post_chat_steer(
    chat_id: str,
    payload: ChatSteerRequest,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    identity, control = await _steer_chat(chat_id, mgr, workspace)
    try:
        receipts = await run_sync_io(
            workspace.transcript_store.list_steers,
            **identity,
            turn_id=payload.turn_id,
        )
    except (KeyError, ValueError):
        receipts = []
    for receipt in receipts:
        if receipt["client_message_id"] == payload.client_message_id:
            if (
                receipt["turn_id"] != payload.turn_id
                or receipt["content"] != payload.content
            ):
                raise HTTPException(409, "idempotency_conflict")
            return receipt
    if control is None or control.turn_id != payload.turn_id:
        raise HTTPException(409, "no_active_turn")
    try:
        return await control.accept(payload.client_message_id, payload.content)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


async def _history_steer(messages, chat, mgr, workspace):
    """Return page-owned receipts and current conversation sync state."""
    if workspace.config.backend != "qwenpaw" or chat.channel != "console":
        return None
    try:
        status = await get_chat_steer(chat.id, None, mgr, workspace)
        receipts = (
            await run_sync_io(
                workspace.transcript_store.history_steers,
                session_id=chat.session_id,
                user_id=chat.user_id,
                channel=chat.channel,
                messages=messages,
            )
            if messages
            else {}
        )
        return {
            "active_turn_id": status["turn_id"],
            "needs_sync": status["needs_sync"]
            or any(
                receipt["status"] == "accepted"
                for values in receipts.values()
                for receipt in values
            ),
            "receipts_by_turn": receipts,
        }
    except Exception:
        logger.warning("History steer projection unavailable", exc_info=True)
        raise HTTPException(503, "Conversation receipts unavailable")


async def _enriched_history_page(page, chat, mgr, workspace, **options):
    """Include receipt bytes in the page budget, keeping the same cursor."""
    budget = options.get("max_bytes", 2 * 1024 * 1024)
    read_budget = budget
    native_capabilities = {}
    while True:
        result = ChatMessagePage(
            messages=page.messages,
            steer=await _history_steer(page.messages, chat, mgr, workspace),
            turn_fork_capabilities=await _history_fork_capabilities(
                page.messages,
                chat,
                mgr,
                workspace,
                native_capabilities=native_capabilities,
            ),
            steer_scope=_history_steer_scope(workspace, chat),
            **_history_metadata(page).model_dump(),
        )
        overflow = len(result.model_dump_json().encode()) - budget
        if overflow <= 0:
            return result
        read_budget -= overflow + 1024
        if read_budget <= 1024:
            raise HTTPException(400, "History page byte limit is too small")
        try:
            page = await _read_history_page(
                workspace,
                chat,
                **{**options, "max_bytes": read_budget},
            )
        except TranscriptPageBudgetError as exc:
            raise HTTPException(
                400,
                "History page byte limit is too small",
            ) from exc
        if page is None:
            raise HTTPException(503, "Conversation history unavailable")


async def _history_fork_capabilities(
    messages,
    chat,
    mgr,
    workspace,
    *,
    native_capabilities=None,
):
    """Resolve each visible turn once without failing history reads."""
    turn_ids = dict.fromkeys(
        position["turn_id"]
        for message in messages
        if isinstance(message.metadata, dict)
        and isinstance(
            position := message.metadata.get("qwenpaw_transcript_position"),
            dict,
        )
        and position.get("turn_id")
    )
    if not turn_ids or _is_app_owned_chat(chat):
        return dict.fromkeys(turn_ids, False)
    cache = {} if native_capabilities is None else native_capabilities
    by_turn = cache.setdefault("by_turn", {})
    try:
        if "state" not in cache:
            cache["state"] = await _chat_fork_state(workspace, chat)
        for turn_id in turn_ids:
            if turn_id not in by_turn:
                by_turn[turn_id] = await _turn_fork_capability(
                    workspace,
                    chat,
                    turn_id,
                    cache["state"],
                )
    except Exception:
        logger.warning("History fork capability unavailable", exc_info=True)
    return {
        turn: by_turn.get(turn, {}).get("can_fork", False) for turn in turn_ids
    }


def _chat_identity(chat) -> dict[str, str]:
    return {
        "session_id": chat.session_id,
        "user_id": chat.user_id,
        "channel": chat.channel,
    }


async def _console_chat(manager, chat_id):
    chat = await manager.get_chat(chat_id)
    if chat is None or _is_app_owned_chat(chat):
        raise HTTPException(404, "Chat not found")
    return chat


async def _chat_fork_state(workspace, chat):
    return await run_sync_io(
        workspace.transcript_store.read_provider_state,
        **_chat_identity(chat),
    )


def _turn_harness(workspace, state, turn_id):
    anchor = state["boundaries"].get(turn_id) or {}
    legacy_binding = state.get("binding") or {}
    return (
        state.get("turn_harnesses", {}).get(turn_id)
        or anchor.get("provider")
        or legacy_binding.get("provider")
        or workspace.config.backend
    )


async def _turn_fork_capability(workspace, chat, turn_id, state):
    backend = _turn_harness(workspace, state, turn_id)
    if backend == "qwenpaw":
        try:
            available = await run_sync_io(
                workspace.transcript_store.can_fork_turn,
                session_id=chat.session_id,
                user_id=chat.user_id,
                channel=chat.channel,
                turn_id=turn_id,
            )
        except (KeyError, ValueError):
            available = False
        return {
            "can_fork": available,
            "reason": None if available else "Incomplete turn boundary",
        }
    descriptor = PluginRegistry().backend_registry.describe(backend)
    if descriptor is None or descriptor.status != "available":
        return {"can_fork": False, "reason": "Backend is unavailable"}
    mode = descriptor.capabilities.fork_mode
    if mode == "none":
        return {"can_fork": False, "reason": "Backend cannot fork"}
    boundaries = state["boundaries"]
    available = (boundaries.get(turn_id) or {}).get("provider") == backend
    if available and mode == "latest":
        available = turn_id == next(
            (
                turn
                for turn in reversed(boundaries)
                if boundaries[turn]["provider"] == backend
            ),
            None,
        )
    return {
        "can_fork": available,
        "reason": None
        if available
        else "This turn has no completed native fork boundary",
    }


@router.get("/{chat_id}/fork-capability")
async def get_fork_capability(
    chat_id: str,
    turn_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Report availability for the Harness that actually produced this turn."""
    chat = await _console_chat(mgr, chat_id)
    return await _turn_fork_capability(
        workspace,
        chat,
        turn_id,
        await _chat_fork_state(workspace, chat),
    )


@router.post("/{chat_id}/fork", response_model=ChatSpec)
async def fork_chat_at_turn(
    chat_id: str,
    payload: ChatForkRequest,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> ChatSpec:
    """Serialize native fork ownership through registration and recovery."""
    async with workspace.task_tracker.native_fork_lock:
        return await run_async_to_completion(
            _fork_chat_at_turn(chat_id, payload, mgr, workspace),
        )


async def _fork_chat_at_turn(chat_id, payload, mgr, workspace) -> ChatSpec:
    """Create an independent conversation at a verified turn boundary."""
    parent = await mgr.get_chat(chat_id)
    if parent is None or _is_app_owned_chat(parent):
        raise HTTPException(status_code=404, detail="Chat not found")
    store = getattr(workspace, "transcript_store", None)
    if store is None:
        raise HTTPException(
            status_code=503,
            detail="Conversation storage is not available",
        )

    await workspace.session.ensure_legacy_migrated(
        session_id=parent.session_id,
        user_id=parent.user_id,
        channel=parent.channel,
    )

    state = await _chat_fork_state(workspace, parent)
    backend = _turn_harness(workspace, state, payload.turn_id)
    boundary = None
    if backend != "qwenpaw":
        pending = await run_sync_io(
            store.pending_fork_for,
            parent.id,
            payload.turn_id,
        )
        if pending is not None:
            await _recover_pending_forks(workspace, pending["child_chat_id"])
            still_pending = await run_sync_io(
                store.pending_fork_for,
                parent.id,
                payload.turn_id,
            )
            if still_pending is not None:
                raise HTTPException(409, "Fork registration is still pending")
            recovered = await mgr.get_chat(pending["child_chat_id"])
            if recovered is not None:
                return recovered
        missing_legacy_boundary = (
            payload.turn_id.startswith("legacy:")
            and payload.turn_id not in state["boundaries"]
        )
        if backend == "qoder" and missing_legacy_boundary:
            await run_sync_io(
                recover_qoder_boundaries,
                store,
                _chat_identity(parent),
            )
        if backend == "codex" and missing_legacy_boundary:
            try:
                await workspace.session.recover_codex_fork_boundary(
                    identity=_chat_identity(parent),
                    cwd=await workspace.harness_project(
                        workspace.config,
                        parent,
                    ),
                )
            except HarnessResumeError as exc:
                raise HTTPException(409, exc.detail()) from exc
        capability = await get_fork_capability(
            chat_id,
            payload.turn_id,
            mgr,
            workspace,
        )
        if not capability["can_fork"]:
            raise HTTPException(409, capability["reason"])
        state = await run_sync_io(
            store.read_provider_state,
            session_id=parent.session_id,
            user_id=parent.user_id,
            channel=parent.channel,
        )
        boundary = state["boundaries"][payload.turn_id]

    child_meta = {
        key: value
        for key, value in parent.meta.items()
        if key != "deletion_pending"
    }
    if parent.channel == "console" and (
        backend != "qwenpaw"
        or backend != workspace.config.backend
        or (child_meta.get("runtime_context") or {}).get("backend")
    ):
        child_meta["runtime_context"] = {
            **(child_meta.get("runtime_context") or {}),
            "backend": backend,
            "backend_initialized": True,
        }
    child = ChatSpec(
        name=parent.name,
        session_id=f"fork-{uuid4()}",
        user_id=parent.user_id,
        channel=parent.channel,
        meta=child_meta,
        source=parent.source,
        group_id=parent.group_id,
        parent_chat_id=parent.id,
        fork_turn_id=payload.turn_id,
    )

    async def complete_fork() -> ChatSpec:
        """Finish every durable fork side effect before cancellation."""
        external_id = None
        copied = False
        try:
            try:
                turn_seq = await run_sync_io(
                    store.fork_at_turn,
                    source_session_id=parent.session_id,
                    source_user_id=parent.user_id,
                    source_channel=parent.channel,
                    source_chat_id=parent.id,
                    turn_id=payload.turn_id,
                    target_session_id=child.session_id,
                    target_user_id=child.user_id,
                    target_channel=child.channel,
                    target_storage_id=child.storage_id,
                    native_context=boundary is not None,
                )
            except KeyError as exc:
                raise HTTPException(404, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            copied = True
            forked = child.model_copy(update={"fork_turn_seq": turn_seq})
            if boundary is not None:
                await run_sync_io(
                    store.begin_pending_fork,
                    forked,
                    backend,
                )
                await run_sync_io(
                    store.mark_pending_fork_calling,
                    forked.id,
                )
                settings = agent_backend_settings(workspace.config, backend)
                try:
                    result = await workspace.backend_runtime.call(
                        backend,
                        "fork_session",
                        settings,
                        session_id=parent.session_id,
                        user_id=parent.user_id,
                        channel=parent.channel,
                        boundary=boundary,
                    )
                    binding_data = (
                        dict(result.data)
                        if isinstance(result, HarnessEvent)
                        else {"external_session_id": result}
                    )
                    binding_data["provider"] = backend
                    external_id = binding_data["external_session_id"]
                except BaseException:
                    await run_sync_io(store.finish_pending_fork, forked.id)
                    raise
                try:
                    await run_sync_io(
                        store.mark_pending_fork_bound,
                        forked.id,
                        external_id,
                    )
                except BaseException:
                    try:
                        await run_sync_io(
                            store.record_provider_fact,
                            session_id=forked.session_id,
                            user_id=forked.user_id,
                            channel=forked.channel,
                            kind="session_bound",
                            data=binding_data,
                        )
                    except Exception:
                        logger.error(
                            "Native fork binding fallback failed",
                            exc_info=True,
                        )
                    raise
                await run_sync_io(
                    store.record_provider_fact,
                    session_id=forked.session_id,
                    user_id=forked.user_id,
                    channel=forked.channel,
                    kind="session_bound",
                    data=binding_data,
                )
            created = await mgr.create_chat(forked)
            if boundary is not None:
                try:
                    await run_sync_io(store.finish_pending_fork, forked.id)
                except Exception:
                    logger.error(
                        "Registered native fork %s left a pending owner",
                        forked.id,
                        exc_info=True,
                    )
            return created
        except BaseException as exc:
            if external_id:
                logger.error(
                    "Native %s fork %s could not be registered for chat %s; "
                    "the provider branch is retained for recovery",
                    backend,
                    external_id,
                    child.id,
                    exc_info=True,
                )
            if copied and not external_id:
                await run_sync_io(
                    store.delete_session,
                    child.session_id,
                    child.user_id,
                    child.channel,
                )
            if boundary is not None and isinstance(exc, Exception):
                raise HTTPException(
                    409,
                    f"Native fork failed: {exc}",
                ) from exc
            raise

    async def can_start_fork() -> bool:
        return await mgr.get_chat(chat_id) is not None

    identity = (parent.session_id, parent.user_id, parent.channel)
    try:
        async with workspace.task_tracker.session_execution(
            identity,
            can_start_fork,
        ):
            return await run_async_to_completion(complete_fork())
    except RunUnavailableError as exc:
        raise HTTPException(409, str(exc)) from exc


# ----- Chat group endpoints -----


@router.get("/groups", response_model=list[ChatGroup])
async def list_chat_groups(
    mgr: ChatManager = Depends(get_chat_manager),
):
    """List built-in and custom groups in display order."""
    return await mgr.list_groups()


@router.post("/groups", response_model=ChatGroup)
async def create_chat_group(
    payload: ChatGroupCreate,
    mgr: ChatManager = Depends(get_chat_manager),
):
    """Create a custom chat group."""
    try:
        return await mgr.create_group(payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/groups/order", response_model=list[ChatGroup])
async def reorder_chat_groups(
    payload: ChatGroupOrderUpdate,
    mgr: ChatManager = Depends(get_chat_manager),
):
    """Replace the complete chat-group display order."""
    try:
        return await mgr.reorder_groups(payload.group_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/groups/{group_id}", response_model=ChatGroup)
async def update_chat_group(
    group_id: str,
    payload: ChatGroupUpdate,
    mgr: ChatManager = Depends(get_chat_manager),
):
    """Rename or pin a mutable chat group."""
    try:
        group = await mgr.update_group(
            group_id,
            name=payload.name,
            pinned=payload.pinned,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if group is None:
        raise HTTPException(status_code=404, detail="Chat group not found")
    return group


@router.delete("/groups/{group_id}", response_model=dict)
async def delete_chat_group(
    group_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
):
    """Delete a custom group and re-home its chats."""
    try:
        deleted = await mgr.delete_group(group_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Chat group not found")
    return {"success": True, "group_id": group_id}


@router.post("/batch-delete", response_model=dict)
async def batch_delete_chats(
    chat_ids: list[str],
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Delete chats by chat IDs.

    Args:
        chat_ids: List of chat IDs
        mgr: Chat manager dependency
    Returns:
        True if deleted, False if failed

    """
    deleted = await _delete_chats(workspace, mgr, chat_ids)
    return {"deleted": deleted}


# ----- Archive endpoints -----


class BatchChatIds(BaseModel):
    """Request body for batch archive/unarchive."""

    chat_ids: list[str] = Field(
        ...,
        max_length=MAX_BATCH_SIZE,
        description="List of chat IDs to process",
    )


@router.post("/actions/batch-archive", response_model=BatchArchiveResult)
async def batch_archive_chats(
    payload: BatchChatIds,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Batch archive chats. Running chats are skipped."""
    tracker = workspace.task_tracker
    return await mgr.batch_archive(
        chat_ids=payload.chat_ids,
        get_status=tracker.get_status,
    )


@router.post("/actions/batch-unarchive", response_model=BatchArchiveResult)
async def batch_unarchive_chats(
    payload: BatchChatIds,
    mgr: ChatManager = Depends(get_chat_manager),
):
    """Batch unarchive chats."""
    return await mgr.batch_unarchive(chat_ids=payload.chat_ids)


@router.post("/{chat_id}/archive", response_model=ChatSpec)
async def archive_chat(
    chat_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Archive a single chat. Idempotent.

    Returns 409 if the chat is currently running.
    """
    status = await workspace.task_tracker.get_status(chat_id)
    try:
        result = await mgr.archive_chat(chat_id, check_status=status)
    except ValueError as e:
        raise HTTPException(
            status_code=409,
            detail="Chat is currently in progress, cannot archive",
        ) from e
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    return result


@router.post("/{chat_id}/unarchive", response_model=ChatSpec)
async def unarchive_chat(
    chat_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
):
    """Unarchive a single chat. Idempotent."""
    result = await mgr.unarchive_chat(chat_id)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    return result


@router.get("/{chat_id}/project-dir", deprecated=True)
async def get_chat_project_dir(
    chat_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Return the Session override and effective project directory.

    Deprecated single-value view; use ``/project-dirs``.
    """
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return await _project_directory_response(chat, workspace)


@router.put("/{chat_id}/project-dir", deprecated=True)
async def set_chat_project_dir(
    chat_id: str,
    body: ProjectDirectoryUpdate,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Persist a validated Session project directory override.

    Deprecated single-value write; stored as a one-entry list so the
    plural endpoints see the same state. Use ``PUT /project-dirs``.
    """

    def _resolve_target() -> Path:
        target = Path(body.project_dir).expanduser().resolve()
        if not target.is_dir():
            raise NotADirectoryError(str(target))
        return target

    try:
        target = await asyncio.to_thread(_resolve_target)
    except NotADirectoryError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Project directory is unavailable: {exc}",
        ) from exc
    chat = await mgr.set_session_project_dirs(
        chat_id,
        [{"path": str(target), "label": None}],
    )
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return await _project_directory_response(chat, workspace)


@router.delete("/{chat_id}/project-dir", deprecated=True)
async def clear_chat_project_dir(
    chat_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Clear the override and inherit the Agent default project directory.

    Deprecated; use ``DELETE /project-dirs``.
    """
    chat = await mgr.set_session_project_dirs(chat_id, None)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return await _project_directory_response(chat, workspace)


@router.get("/{chat_id}/project-dirs", response_model=ProjectDirsResponse)
async def get_chat_project_dirs(
    chat_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Return this chat's effective project-directory list, primary first."""
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return await _project_dirs_response(chat, workspace)


@router.put("/{chat_id}/project-dirs", response_model=ProjectDirsResponse)
async def set_chat_project_dirs(
    chat_id: str,
    payload: ProjectDirsRequest,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Bind this chat to an ordered project-directory list.

    The first entry is the primary project directory. The override is
    persisted server-side, so it survives a page reload or a different
    browser. It takes effect on the **next** turn — an in-flight turn
    keeps the directories it started with.

    Paths that do not exist are rejected here (rather than stored and
    flagged) because this endpoint is the point where the user picks
    them and can still correct the mistake. Duplicate paths
    (case-insensitive) are collapsed, keeping the first occurrence.
    """
    from ...services.project_directory import (
        MAX_PROJECT_DIRS,
        normalize_project_dir_list,
    )

    def _normalize() -> tuple[list[dict], Optional[str], int]:
        """Normalize and existence-check in one worker thread.

        The ``is_dir()`` calls belong in here with the ``resolve()`` that
        ``normalize_project_dir_list`` does: leaving them on the event
        loop meant up to ``MAX_PROJECT_DIRS`` blocking stats per request,
        and one unresponsive mount stalled every other connection.
        """
        entries = normalize_project_dir_list(
            [entry.model_dump() for entry in payload.project_dirs],
        )
        missing = next(
            (str(path) for path, _label in entries if not path.is_dir()),
            None,
        )
        stored = [
            {"path": str(path), "label": label} for path, label in entries
        ]
        return stored, missing, len(entries)

    stored, missing, count = await asyncio.to_thread(_normalize)
    if not count:
        raise HTTPException(
            status_code=422,
            detail="project_dirs must contain at least one valid entry",
        )
    if count > MAX_PROJECT_DIRS:
        raise HTTPException(
            status_code=422,
            detail=f"Too many project dirs (max {MAX_PROJECT_DIRS})",
        )
    if missing is not None:
        raise HTTPException(
            status_code=422,
            detail=f"Not a directory: {missing}",
        )

    updated = await mgr.set_session_project_dirs(chat_id, stored)
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    return await _project_dirs_response(updated, workspace)


@router.delete(
    "/{chat_id}/project-dirs",
    response_model=ProjectDirsResponse,
)
async def clear_chat_project_dirs(
    chat_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Drop this chat's override so it inherits the agent default again."""
    updated = await mgr.set_session_project_dirs(chat_id, None)
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    return await _project_dirs_response(updated, workspace)


@router.get(f"/thinking-default")
async def get_default_thinking(
    provider_id: str | None = None,
    model: str | None = None,
    workspace=Depends(get_workspace),
    harness: Literal["qwenpaw"] | None = None,
):
    """Expose the agent default for a not-yet-created session."""
    selected = (
        ModelSlotConfig(provider_id=provider_id, model=model)
        if provider_id and model
        else None
    )
    return await thinking_view(
        workspace,
        model_override=selected,
        native_draft=harness == "qwenpaw",
    )


@router.get(f"/{{chat_id}}/thinking")
async def get_chat_thinking(
    chat_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Read the session override and effective model-specific setting."""
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, f"Chat not found")
    return await thinking_view(
        workspace,
        model_override=session_model(chat.meta),
        meta=chat.meta,
        chat=chat,
    )


@router.put(f"/{{chat_id}}/thinking")
async def set_chat_thinking(
    chat_id: str,
    preference: ThinkingPreference,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
    model_key: str | None = None,
):
    """Persist a preference for subsequent turns of this session only."""
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, f"Chat not found")
    view = await thinking_view(
        workspace,
        preference,
        session_model(chat.meta),
        chat=chat,
    )
    if model_key is not None and model_key != view[f"model_key"]:
        raise HTTPException(409, f"Session model changed; reload its settings")
    if preference.level != f"inherit" and view[f"reason"] is not None:
        raise HTTPException(422, f"Thinking setting is invalid for this model")
    chat = await mgr.set_session_thinking(
        chat_id,
        preference,
        view[f"model_key"],
    )
    if chat is None:
        raise HTTPException(404, f"Chat not found")
    return await thinking_view(
        workspace,
        model_override=session_model(chat.meta),
        meta=chat.meta,
        chat=chat,
    )


@router.put(f"/{{chat_id}}/model")
async def set_chat_model(
    chat_id: str,
    model: ModelSlotConfig | None = Body(None),
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Select the model for this conversation only."""
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, f"Chat not found")
    view = await thinking_view(workspace, model_override=model, chat=chat)
    if model is not None and (view[f"provider_id"], view[f"model"]) != (
        model.provider_id,
        model.model,
    ):
        raise HTTPException(422, f"Model provider is unavailable")
    chat = await mgr.set_session_model(
        chat_id,
        model.model_dump() if model else None,
    )
    if chat is None:
        raise HTTPException(404, f"Chat not found")
    return await thinking_view(
        workspace,
        model_override=session_model(chat.meta),
        meta=chat.meta,
        chat=chat,
    )


# ----- Existing CRUD endpoints -----


class SessionHarnessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(default=None, min_length=1, max_length=256)
    reasoning_effort: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
    )
    approval_preset: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
    )


class HarnessSwitchExpectation(BaseModel):
    """The choices shown before switching. None of these grant permission."""

    source: str
    source_approval: str | None
    target: str
    target_approval: str | None


class HarnessSwitchPreview(BaseModel):
    """Unsaved chats have only the local draft. Never use it to authorize a write."""

    chat_id: str | None = None
    source: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=128)
    draft_presets: dict[str, str] = Field(default_factory=dict)


@router.post("/harness/preview")
async def preview_chat_harness(
    body: HarnessSwitchPreview,
    workspace=Depends(get_workspace),
):
    if body.chat_id is not None:
        chat = await _console_chat(workspace.chat_manager, body.chat_id)
        source = await workspace.chat_harness(workspace.config, chat)
        runtime = (chat.meta or {}).get("runtime_context") or {}
    else:
        source = body.source
        runtime = {
            "harness_settings": {
                name: {"approval_preset": preset}
                for name, preset in body.draft_presets.items()
            },
        }
    return preview_switch(
        workspace.config,
        workspace.backend_runtime.approval_capabilities,
        runtime,
        source,
        body.target,
    )


class HarnessApprovalPreview(BaseModel):
    backend: str = Field(min_length=1, max_length=128)
    chat_id: str | None = None
    project_dir: str | None = None
    model: str | None = Field(default=None, max_length=256)


@router.post("/harness/approval-preview", include_in_schema=False)
async def preview_chat_approval(
    body: HarnessApprovalPreview,
    workspace=Depends(get_workspace),
):
    """Display only. Never use native discovery to authorize a switch or turn."""
    backend = body.backend
    config = workspace.config
    chat = None
    runtime = {}
    if body.chat_id:
        chat = await _console_chat(workspace.chat_manager, body.chat_id)
        if await workspace.chat_harness(config, chat) != backend:
            return {"mode": None}
        runtime = (chat.meta or {}).get("runtime_context") or {}
    approval = chat_approval(
        config,
        backend,
        runtime,
        workspace.backend_runtime.approval_capabilities(backend),
    )
    if not approval or approval.key == "unavailable":
        return {"mode": None}
    if approval.preset:
        return {"mode": approval.preset.mode}

    settings = agent_backend_settings(config, backend)
    saved = (runtime.get("harness_settings") or {}).get(backend, {})
    model = saved.get("model") if chat else body.model
    if model:
        settings["model"] = model
    try:
        if not chat and body.project_dir:
            directory = await run_sync_io(
                normalize_dir_entry,
                body.project_dir,
            )
            if not directory or not directory.exists:
                return {"mode": None}
            cwd = directory.path
        else:
            cwd = await workspace.harness_project(config, chat)
        mode = await asyncio.wait_for(
            workspace.backend_runtime.call(
                backend,
                "preview_approval",
                settings,
                cwd=cwd,
            ),
            timeout=5,
        )
    except (SDKError, OSError, ValueError, asyncio.TimeoutError):
        return {"mode": None}
    return {"mode": mode if mode in get_args(HarnessApprovalMode) else None}


class SessionBackendUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backend_id: str | None = Field(min_length=1, max_length=128)
    settings: SessionHarnessSettings | None = None
    expected_switch: HarnessSwitchExpectation | None = None
    migrate_approval: bool = False
    preferences_only: bool = False
    draft_settings: dict[str, SessionHarnessSettings] = Field(
        default_factory=dict,
    )


async def _backend_preference_catalog(workspace, backend_id, preferences):
    """Resolve plugin capabilities and models before locking chat admission."""
    from ...config.config import load_agent_config_async

    if not preferences:
        return None
    if not backend_id or backend_id == "qwenpaw":
        raise HTTPException(422, "Native models use the chat model settings")
    try:
        runtime = workspace.backend_runtime
        capabilities = runtime.require_session_handoff(backend_id)
        if preferences.get("model") and not capabilities.model_selection:
            raise HTTPException(
                422,
                "This backend does not support model selection",
            )
        if (
            preferences.get("reasoning_effort")
            and not capabilities.reasoning_effort
        ):
            raise HTTPException(
                422,
                "This backend does not support reasoning effort",
            )
        if not (
            preferences.get("model") or preferences.get("reasoning_effort")
        ):
            return None
        config = await load_agent_config_async(workspace.agent_id)
        defaults = agent_backend_settings(config, backend_id)
        models = await runtime.call(backend_id, "models", defaults)
        return models, defaults
    except SDKError as exc:
        raise HTTPException(409, str(exc)) from exc


def _check_preferred_model(catalog, preferences):
    models, defaults = catalog
    selected = preferences.get("model") or defaults.get("model")
    model = (
        next((m for m in models if m.id == selected), None)
        if selected
        else next(
            (m for m in models if m.is_default),
            next(iter(models), None),
        )
    )
    if model is None:
        raise HTTPException(422, "Model unavailable for this backend")
    effort = preferences.get("reasoning_effort")
    if effort and effort not in model.reasoning_efforts:
        raise HTTPException(422, "Unsupported reasoning effort for this model")
    return model


async def _chat_has_started(workspace, chat):
    """Whether a turn or a native thread already belongs to this chat.

    A turn that was sent and then failed counts: it may have been read.
    """
    await workspace.session.ensure_legacy_migrated(**_chat_identity(chat))
    state = await _chat_fork_state(workspace, chat)
    return bool(
        state["has_history"]
        or state["binding"]
        or state["has_failed_delivery"],
    )


async def _first_choice_came_late(workspace, chat, target):
    """A started chat keeps its Harness and settings, whatever a draft says.

    Returns that chat as it is now, or None while it has not started.
    """
    if not await _chat_has_started(workspace, chat):
        return None
    # The turn that started the chat may have come with another choice.
    current = await _console_chat(workspace.chat_manager, chat.id)
    if target and target != await workspace.chat_harness(
        workspace.config,
        current,
    ):
        raise HTTPException(
            409,
            "This chat already has history. Select its Harness again before sending.",
        )
    return current


async def save_session_backend(workspace, chat, choice, *, if_unset=False):
    from ...config.config import load_agent_config_async

    if chat.channel != "console":
        raise HTTPException(
            422,
            "Backend switching is available in console chats",
        )
    target = choice.backend_id
    late = if_unset and await _first_choice_came_late(workspace, chat, target)
    if late:
        return late
    if choice.draft_settings and not if_unset:
        raise HTTPException(
            422,
            "Initial settings are only accepted with the first message",
        )
    if choice.migrate_approval and (
        not choice.preferences_only
        or not choice.settings
        or not choice.settings.approval_preset
        or choice.settings.model_fields_set != {"approval_preset"}
        or if_unset
    ):
        raise HTTPException(422, "Expected a saved chat permission only")
    updates = dict(choice.draft_settings)
    if target in updates:
        raise HTTPException(422, "The same backend was specified twice")
    if choice.preferences_only and not (choice.settings and target):
        raise HTTPException(
            422,
            "Specify the backend and chat preferences to update",
        )
    if choice.settings is not None or target is not None:
        updates[target] = choice.settings

    patches = {}
    catalogs = {}
    for backend, settings in updates.items():
        patch = settings.model_dump(exclude_unset=True) if settings else {}
        if "model" in patch and patch["model"] is None:
            patch.setdefault("reasoning_effort", None)
        if backend == "qwenpaw" and set(patch) == {"approval_preset"}:
            if choice.migrate_approval:
                raise HTTPException(422, "Expected a plugin permission")
            presets = NATIVE_PRESETS
        else:
            catalog = await _backend_preference_catalog(
                workspace,
                backend,
                patch,
            )
            if catalog is not None:
                catalogs[backend] = catalog
            if patch.get("approval_preset"):
                caps = workspace.backend_runtime.require_session_handoff(
                    backend,
                )
                presets = caps.approval_presets
        if patch.get("approval_preset"):
            preset = next(
                (p for p in presets if p.id == patch["approval_preset"]),
                None,
            )
            if not preset:
                raise HTTPException(422, "Unknown chat permission")
        if patch:
            patches[backend] = patch

    async with workspace.task_tracker.edit_idle_chat(chat) as idle:
        if not idle:
            raise HTTPException(409, "Wait for the active chat turn to finish")
        current = await workspace.chat_manager.get_chat(chat.id)
        if current is None:
            raise HTTPException(404, "Chat not found")
        # A first turn may have ended while the model catalog was read.
        late = if_unset and await _first_choice_came_late(
            workspace,
            current,
            target,
        )
        if late:
            return late
        runtime = (current.meta or {}).get("runtime_context") or {}
        source = await workspace.chat_harness(workspace.config, current)
        if choice.preferences_only:
            effective = source
            if source != target:
                raise HTTPException(
                    409,
                    "The chat backend changed. Review its current selection before saving.",
                )
        else:
            effective = (
                target
                or (await load_agent_config_async(workspace.agent_id)).backend
            )
            if effective != "qwenpaw":
                try:
                    if effective == source:
                        workspace.backend_runtime._entry(effective)
                    else:
                        workspace.backend_runtime.require_session_handoff(
                            effective,
                        )
                except HarnessOperationNotSupportedError as exc:
                    # The first choice of a chat without history is no
                    # switch, whether or not it comes with a message.
                    if await _chat_has_started(workspace, current):
                        raise HTTPException(409, str(exc)) from exc
                except SDKError as exc:
                    raise HTTPException(409, str(exc)) from exc
        if choice.migrate_approval:
            # A browser preference is only an upper bound. Never overwrite a
            # decision saved by another tab or relax the current Agent policy.
            saved = (runtime.get("harness_settings") or {}).get(source, {})
            if saved.get("approval_preset"):
                return current
            active = _effective_approval(workspace, current, source)
            prior = Approval(preset.id, preset.settings, preset)
            if active is None or not prior.accepts(
                active.key,
                caps.approval_presets,
            ):
                return current
        if choice.expected_switch is not None or (
            not if_unset and source != effective
        ):
            # Recompute under the idle guard. A preview never grants a write
            # or lets another tab silently replace the confirmed policy.
            plan = preview_switch(
                workspace.config,
                workspace.backend_runtime.approval_capabilities,
                runtime,
                source,
                effective,
            )
            if (
                choice.expected_switch is None
                or choice.expected_switch.model_dump()
                != plan["expected_switch"]
                or any(
                    "approval_preset" in patch for patch in patches.values()
                )
            ):
                raise HTTPException(
                    409,
                    {
                        "code": "harness_switch_changed",
                        "message": "The chat permissions changed. Review them before switching.",
                    },
                )
        saved = runtime.get("harness_settings") or {}
        for backend, catalog in catalogs.items():
            combined = {**saved.get(backend, {}), **patches[backend]}
            model = _check_preferred_model(catalog, combined)
            # The Agent's level is only inherited together with its model.
            # Save a compatible one with a model that the chat selects.
            _, defaults = catalog
            inherited = defaults.get("reasoning_effort")
            if (
                model.id != defaults.get("model")
                and "reasoning_effort" not in combined
                and inherited in model.reasoning_efforts
            ):
                patches[backend]["reasoning_effort"] = inherited
        updated = await workspace.chat_manager.set_session_backend(
            chat.id,
            target,
            preferences=patches.pop(target, None),
            draft_settings=patches,
            preferences_only=choice.preferences_only,
            if_unset=if_unset,
        )
        if updated is None:
            raise HTTPException(404, "Chat not found")
        return updated


async def _chat_harness_view(workspace, chat):
    runtime = (chat.meta or {}).get("runtime_context") or {}
    backend = await workspace.chat_harness(workspace.config, chat)
    notice, needs_handoff = None, False
    store = workspace.transcript_store
    if store is not None:
        identity = _chat_identity(chat)
        notice = await asyncio.to_thread(
            store.latest_delivery_notice,
            **identity,
        )
        # Preview the same gap used on send. Selecting a Harness must not
        # open a native thread or deliver any messages.
        state = await asyncio.to_thread(
            store.harness_resume_state,
            harness=backend,
            **identity,
        )
        needs_handoff = state.needs_handoff
    approval = _effective_approval(workspace, chat, backend)
    return {
        "backend_id": runtime.get("backend"),
        "effective_harness": backend,
        "effective_approval": approval.key if approval else None,
        "settings": runtime.get("harness_settings") or {},
        "delivery_notice": notice,
        "needs_handoff": needs_handoff,
    }


@router.get("/{chat_id}/regeneration-input")
async def get_regeneration_input(
    chat_id: str,
    turn_id: str,
    workspace=Depends(get_workspace),
):
    chat = await _console_chat(workspace.chat_manager, chat_id)
    identity = _chat_identity(chat)
    await workspace.session.ensure_legacy_migrated(**identity)
    original = await run_sync_io(
        workspace.transcript_store.regeneration_input,
        **identity,
        turn_id=turn_id,
    )
    if original is None:
        raise HTTPException(
            409,
            "The regeneration target is no longer the last turn",
        )
    return {
        **original,
        "effective_harness": await workspace.chat_harness(
            workspace.config,
            chat,
        ),
    }


@router.get("/{chat_id}/harness")
async def get_chat_harness(
    chat_id: str,
    workspace=Depends(get_workspace),
    draft: bool = False,
):
    chat = await _console_chat(workspace.chat_manager, chat_id)
    if not draft:
        return await _chat_harness_view(workspace, chat)
    # The browser holds a first choice that it has not seen saved. Whether
    # one can still start this chat follows the rule of the first message.
    started = await _first_choice_came_late(workspace, chat, None)
    chat = started or chat
    runtime = (chat.meta or {}).get("runtime_context") or {}
    return {
        **await _chat_harness_view(workspace, chat),
        "accepts_draft": not (
            started
            or runtime.get("backend")
            or runtime.get("backend_initialized")
            or runtime.get("harness_settings")
        ),
    }


@router.put("/{chat_id}/harness")
async def set_chat_harness(
    chat_id: str,
    body: SessionBackendUpdate,
    workspace=Depends(get_workspace),
):
    chat = await _console_chat(workspace.chat_manager, chat_id)
    updated = await save_session_backend(workspace, chat, body)
    return await _chat_harness_view(workspace, updated)


def _effective_approval(workspace, chat, harness, expected_approval=None):
    try:
        return chat_approval(
            workspace.config,
            harness,
            (chat.meta or {}).get("runtime_context"),
            workspace.backend_runtime.approval_capabilities(harness),
            expected_approval,
        )
    except ApprovalChanged as exc:
        raise HTTPException(
            409,
            {
                "code": "harness_approval_changed",
                "message": str(exc),
                "effective_approval": exc.current,
            },
        ) from exc


async def check_harness_selection(
    workspace,
    chat,
    *,
    expected=None,
    expected_approval=None,
):
    """Check only local state. Also called within the run registration lock."""
    harness = await workspace.chat_harness(workspace.config, chat)
    if expected is not None and expected != harness:
        raise HTTPException(
            409,
            "The chat Harness changed. Review its current selection.",
        )
    approval = _effective_approval(workspace, chat, harness, expected_approval)
    if approval and approval.key == "unavailable":
        raise HTTPException(
            409,
            {
                "code": "harness_approval_unavailable",
                "message": "This Harness cannot apply the chat permissions.",
            },
        )
    return harness, approval


async def check_harness_admission(
    workspace,
    chat,
    *,
    expected=None,
    expected_approval=None,
    verify_live=True,
):
    """Check local ownership on every request and probe the CLI at preflight."""
    harness, approval = await check_harness_selection(
        workspace,
        chat,
        expected=expected,
        expected_approval=expected_approval,
    )
    issue = None
    if harness != "qwenpaw":
        try:
            cwd = await workspace.harness_project(
                workspace.config,
                chat,
                harness,
            )
            await workspace.backend_runtime.resume_binding(
                harness,
                _chat_identity(chat),
                cwd=cwd,
                verify_live=verify_live,
                allow_legacy=True,
            )
        except HarnessResumeError as exc:
            issue = exc.detail()
        except SDKError as exc:
            if not str(exc).startswith("backend_unavailable:"):
                raise
            issue = {
                "code": "backend_unavailable",
                "harness": harness,
                "message": str(exc).removeprefix("backend_unavailable: "),
            }
        except ValueError as exc:
            issue = {
                "code": "harness_project_unavailable",
                "harness": harness,
                "message": str(exc),
            }
    return {
        "harness": harness,
        "issue": issue,
        "effective_approval": approval.key if approval else None,
    }


@router.get("/{chat_id}/harness/admission")
async def get_harness_admission(
    chat_id: str,
    expected: str | None = None,
    expected_approval: str | None = None,
    workspace=Depends(get_workspace),
):
    chat = await _console_chat(workspace.chat_manager, chat_id)
    return await check_harness_admission(
        workspace,
        chat,
        expected=expected,
        expected_approval=expected_approval,
    )


class HarnessReplacementRequest(BaseModel):
    harness: str
    revision: str = Field(min_length=64, max_length=64)
    project: str


@router.post("/{chat_id}/harness/replacement", status_code=204)
async def authorize_harness_replacement(
    chat_id: str,
    payload: HarnessReplacementRequest,
    workspace=Depends(get_workspace),
):
    """Keep the draft and old binding, recording only the user's decision."""
    try:
        async with workspace.task_tracker.prevent_new_runs([chat_id]):
            chat = await _console_chat(workspace.chat_manager, chat_id)
            if await workspace.task_tracker.get_status(chat_id) != "idle":
                raise HTTPException(
                    409,
                    "Wait for the current turn to finish.",
                )
            admission = await check_harness_admission(workspace, chat)
            identity = _chat_identity(chat)
            state = await run_sync_io(
                workspace.transcript_store.harness_resume_state,
                harness=payload.harness,
                **identity,
            )
            token = {"revision": payload.revision, "project": payload.project}
            if admission["harness"] != payload.harness:
                raise HTTPException(409, "The chat Harness changed.")
            if not admission["issue"]:
                pending = state.replacement or {}
                if (
                    pending.get("revision") == payload.revision
                    and pending.get("cwd") == payload.project
                ):
                    return
            if (admission["issue"] or {}).get("replacement") != token:
                raise HTTPException(
                    409,
                    "Review the current chat and project again.",
                )
            await run_sync_io(
                workspace.transcript_store.authorize_harness_replacement,
                harness=payload.harness,
                revision=payload.revision,
                cwd=payload.project,
                **identity,
            )
    except (RunUnavailableError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{chat_id}/status", response_model=ChatStatusResponse)
async def get_chat_status(
    chat_id: str,
    workspace=Depends(get_workspace),
) -> ChatStatusResponse:
    """Return agent-scoped run status without reading chat persistence."""
    status = await workspace.task_tracker.get_status(chat_id)
    return ChatStatusResponse(status=status)


@router.get("/{chat_id}/messages", response_model=ChatMessagePage)
async def get_chat_messages(
    chat_id: str,
    before: Optional[str] = Query(None),
    after_message_id: str | None = None,
    before_message_id: str | None = None,
    wait_for_migration: bool = False,
    limit: int = Query(5, ge=1, le=100),
    max_bytes: Annotated[
        int,
        Query(ge=2048, le=4 * 1024 * 1024),
    ] = 2
    * 1024
    * 1024,
    include_app_owned: bool = Query(
        True,
        description=(
            "Allow reading PawApp-owned chat history. The main Chat surface "
            "opts out so app dialogues stay inside their owning app."
        ),
    ),
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> ChatMessagePage:
    """Return one byte-bounded page of durable chat messages."""
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    if not include_app_owned and _is_app_owned_chat(chat):
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    if wait_for_migration:
        await workspace.session.ensure_legacy_migrated(
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel=chat.channel,
        )
    try:
        page = await _read_history_page(
            workspace,
            chat,
            before=before,
            after_message_id=after_message_id,
            before_message_id=before_message_id,
            limit=limit,
            max_bytes=max_bytes,
        )
    except TranscriptPageBudgetError as exc:
        raise HTTPException(
            status_code=400,
            detail="History page byte limit is too small",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid history cursor",
        ) from exc
    if page is None:
        snapshot = await _read_workspace_legacy_snapshot(workspace, chat)
        if snapshot is None:
            return ChatMessagePage()
        return ChatMessagePage(
            messages=snapshot.messages,
            migration_pending=True,
        )
    return await _enriched_history_page(
        page,
        chat,
        mgr,
        workspace,
        before=before,
        after_message_id=after_message_id,
        before_message_id=before_message_id,
        limit=limit,
        max_bytes=max_bytes,
    )


@router.get(
    "/{chat_id}/user-messages",
    response_model=ChatUserMessagePage,
)
async def get_chat_user_messages(
    chat_id: str,
    before: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    include_app_owned: bool = Query(False),
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> ChatUserMessagePage:
    """Return lightweight user-message entries for history navigation."""
    chat = await mgr.get_chat(chat_id)
    if chat is None or (not include_app_owned and _is_app_owned_chat(chat)):
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    try:
        page = await _read_user_message_page(
            workspace,
            chat,
            before=before,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid history cursor",
        ) from exc
    if page is None:
        snapshot = await _read_workspace_legacy_snapshot(workspace, chat)
        if snapshot is None:
            return ChatUserMessagePage()
        items = _legacy_user_messages(snapshot.messages)
        return ChatUserMessagePage(total=len(items), items=items)
    return ChatUserMessagePage(
        total=page.total,
        items=[
            ChatUserMessage(
                message_id=item.message_id,
                client_message_id=item.client_message_id,
                preview=item.preview,
                created_at=item.created_at,
                anchor=item.anchor,
            )
            for item in page.items
        ],
        has_more=page.has_more,
        next_before=page.next_before,
        snapshot=page.snapshot,
    )


@router.get("/{chat_id}/user-messages/{message_id}")
async def get_chat_user_message_text(
    chat_id: str,
    message_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict[str, str]:
    """Recall one full input while keeping the navigation index lightweight."""
    chat = await mgr.get_chat(chat_id)
    if chat is None or _is_app_owned_chat(chat):
        raise HTTPException(status_code=404, detail="Chat not found")
    store = _history_store(workspace)
    text = None
    if store is not None:
        await _ensure_history_migrated(workspace, chat)
        try:
            text = await asyncio.to_thread(
                store.get_user_message_text,
                session_id=chat.session_id,
                user_id=chat.user_id,
                channel=chat.channel,
                message_id=message_id,
            )
        except ConversationHistoryError as exc:
            raise HTTPException(
                status_code=503,
                detail="History temporarily unavailable",
            ) from exc
    if text is None:
        snapshot = await _read_workspace_legacy_snapshot(workspace, chat)
        if snapshot is not None:
            for message in snapshot.messages:
                if message.id == message_id and message.role == Role.USER:
                    text = _legacy_message_text(message)
                    break
    if text is None:
        raise HTTPException(status_code=404, detail="Message not found")
    return {"text": text}


@router.get("/{chat_id}", response_model=ChatHistory)
async def get_chat(
    chat_id: str,
    background_tasks: BackgroundTasks,
    full_history: bool = True,
    include_app_owned: bool = Query(
        True,
        description=(
            "Allow reading PawApp-owned chat history. The main Chat surface "
            "opts out so app dialogues stay inside their owning app."
        ),
    ),
    mgr: ChatManager = Depends(get_chat_manager),
    session: DatabaseSession = Depends(get_session),
    workspace=Depends(get_workspace),
):
    """Get detailed information about a specific chat by UUID.

    Args:
        request: FastAPI request (for agent context)
        chat_id: Chat UUID
        mgr: Chat manager dependency
        session: DatabaseSession dependency

    Returns:
        ChatHistory with messages and status (idle/running)

    Raises:
        HTTPException: If chat not found (404)
    """
    del background_tasks
    chat_spec = await mgr.get_chat(chat_id)
    if not chat_spec:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    if not include_app_owned and _is_app_owned_chat(chat_spec):
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )

    from ...config.config import load_agent_config_async

    status = await workspace.task_tracker.get_status(chat_id)
    config = await load_agent_config_async(workspace.agent_id)
    backend = config.backend

    transcript_page = await _read_history_page(
        workspace,
        chat_spec,
        limit=100 if full_history else 5,
        max_bytes=sys.maxsize if full_history else 2 * 1024 * 1024,
        max_content_blocks=sys.maxsize if full_history else 40,
    )
    if transcript_page is not None and (
        backend == "qwenpaw" or transcript_page.messages
    ):
        context_state = await _read_context_state(session, chat_spec)
        if full_history:
            messages = list(transcript_page.messages)
            page = transcript_page
            while page.has_more:
                page = await _read_history_page(
                    workspace,
                    chat_spec,
                    before=page.next_before,
                    limit=100,
                    max_bytes=sys.maxsize,
                    max_content_blocks=sys.maxsize,
                )
                if page is None:
                    raise HTTPException(
                        503,
                        "Conversation history unavailable",
                    )
                messages = list(page.messages) + messages
            return ChatHistory(
                messages=messages,
                steer=await _history_steer(
                    messages,
                    chat_spec,
                    mgr,
                    workspace,
                ),
                turn_fork_capabilities=await _history_fork_capabilities(
                    messages,
                    chat_spec,
                    mgr,
                    workspace,
                ),
                status=status,
                steer_scope=_history_steer_scope(workspace, chat_spec),
                history=ChatHistoryMetadata(),
                context_state=context_state,
            )
        enriched = await _enriched_history_page(
            transcript_page,
            chat_spec,
            mgr,
            workspace,
            limit=5,
            max_bytes=2 * 1024 * 1024 - 1024,
            max_content_blocks=40,
        )
        return ChatHistory(
            messages=enriched.messages,
            steer=enriched.steer,
            turn_fork_capabilities=enriched.turn_fork_capabilities,
            status=status,
            steer_scope=enriched.steer_scope,
            history=ChatHistoryMetadata(
                has_more=enriched.has_more,
                next_before=enriched.next_before,
                snapshot=enriched.snapshot,
            ),
            context_state=context_state,
        )
    if backend == "qwenpaw":
        if hasattr(session, "get_legacy_snapshot"):
            snapshot = await _read_legacy_snapshot(session, chat_spec)
            if snapshot is not None:
                return ChatHistory(
                    messages=snapshot.messages,
                    status=status,
                    history=ChatHistoryMetadata(migration_pending=True),
                    context_state=None,
                )
            context_state = await _read_context_state(session, chat_spec)
            return ChatHistory(
                messages=[],
                status=status,
                history=ChatHistoryMetadata(),
                context_state=context_state,
            )

    context_state = await _read_context_state(session, chat_spec)
    state = await session.get_session_state_dict(
        chat_spec.session_id,
        chat_spec.user_id,
        chat_spec.channel,
    )
    context = ((state.get("agent") or {}).get("state") or {}).get("context")
    if not context and backend != "qwenpaw":
        try:
            await workspace.backend_runtime.hydrate_session(
                backend,
                session_id=chat_spec.session_id,
                user_id=chat_spec.user_id,
                channel=chat_spec.channel,
                settings=dict(config.backend_settings),
            )
            state = await session.get_session_state_dict(
                chat_spec.session_id,
                chat_spec.user_id,
                chat_spec.channel,
            )
        except Exception:
            logger.debug(
                "Third-party session recovery failed for %s",
                chat_spec.session_id,
                exc_info=True,
            )

    if not state:
        return ChatHistory(
            messages=[],
            status=status,
            history=ChatHistoryMetadata(),
            context_state=context_state,
        )

    messages = await asyncio.to_thread(session_state_to_messages, state)
    return ChatHistory(
        messages=messages,
        status=status,
        history=ChatHistoryMetadata(),
        context_state=context_state,
    )


@router.put("/{chat_id}", response_model=ChatSpec)
async def update_chat(
    chat_id: str,
    spec: ChatUpdate,
    mgr: ChatManager = Depends(get_chat_manager),
):
    """Update an existing chat.

    Args:
        chat_id: Chat UUID
        spec: Partial chat update payload
        mgr: Chat manager dependency

    Returns:
        Updated chat spec

    Raises:
        HTTPException: If chat not found (404)
    """
    try:
        updated = await mgr.patch_chat(chat_id, spec)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    return updated


@router.delete("/{chat_id}", response_model=dict)
async def delete_chat(
    chat_id: str,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Delete a chat by UUID.

    Args:
        chat_id: Chat UUID
        mgr: Chat manager dependency

    Returns:
        True if deleted, False if failed

    Raises:
        HTTPException: If chat not found (404)
    """
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        store = getattr(workspace, "transcript_store", None)
        if store is not None and await run_sync_io(
            store.has_pending_deletion,
            chat_id,
        ):
            await recover_pending_deletions(workspace, chat_id)
            return {"deleted": True}
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    deleted = await _delete_chats(workspace, mgr, [chat_id])
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    return {"deleted": True}
