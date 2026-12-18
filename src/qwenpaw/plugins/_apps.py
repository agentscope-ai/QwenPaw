# -*- coding: utf-8 -*-
"""PawApp adapter using authenticated identity and existing host services."""

import asyncio
import hashlib
import json
import re
import weakref
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING
from dataclasses import dataclass, field, fields, is_dataclass, replace
from collections.abc import Mapping

from .apps import (
    AppContext,
    CancelResult,
    ChatRequest,
    ChatReply,
    HttpResponse,
    SessionSummary,
    WorkspaceSummary,
    StreamingResponse,
    FileResponse,
    TaskSnapshot,
    WebSocket,
)
from .errors import SDKError, SDKAccessError, StaleContextError
from .storage import PluginStorage, MediaStore
from ._events import _message, approval_snapshot, chat_event


if TYPE_CHECKING:
    from ..app.sessions.runtime import RunRequest


@dataclass
class _TaskRecord:
    """Public status and the exact submission this plugin may cancel."""

    snapshot: TaskSnapshot
    work: "RunRequest | None" = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def publish(self, snapshot):
        self.snapshot = snapshot
        self.changed.set()
        self.changed = asyncio.Event()


def plain(value):
    if is_dataclass(value):
        return {
            field.name: plain(getattr(value, field.name))
            for field in fields(value)
            if not field.name.startswith("_")
        }
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(item) for item in value]
    return value


def wire_event(value):
    """Restore the existing frontend wire envelope from finite public DTOs."""
    from .events import ChatEvent, StreamContent, StreamMessage
    from ._event_json import event_dict

    if isinstance(value, (ChatEvent, StreamContent, StreamMessage)):
        return event_dict(value)
    if is_dataclass(value):
        data = {
            field.name: wire_event(getattr(value, field.name))
            for field in fields(value)
            if field.name != "attributes"
        }
        return {**plain(getattr(value, "attributes", {})), **data}
    if isinstance(value, (tuple, list)):
        return [wire_event(item) for item in value]
    return plain(value)


class CapabilityContext:  # pylint: disable=protected-access
    """Internal bridge to PawApp's single standard route implementation."""

    def __init__(self, context):
        self.public = context
        self.app_id = context.app_id
        self.storage = CapabilityStorage(context.storage)

    async def chat(
        self,
        message,
        *,
        session_id=None,
        skill=None,
        request_id=None,
    ):
        return await self.public.chat(
            ChatRequest(message, session_id, skill, request_id),
        )

    def chat_stream(
        self,
        message,
        *,
        session_id=None,
        skill=None,
        request_id=None,
    ):
        return self.public.chat_stream(
            ChatRequest(message, session_id, skill, request_id),
        )

    async def get_session_history(self, session_id):
        return [
            wire_event(item) for item in await self.public.history(session_id)
        ]

    async def list_chat_sessions(self):
        return [plain(item) for item in await self.public.sessions()]

    async def create_chat_session(self, *, name):
        return plain(await self.public.create_session(name=name))

    async def rename_chat_session(self, chat_id, *, name):
        return plain(await self.public.rename_session(chat_id, name))

    async def archive_chat_session(self, chat_id):
        services = self.public._services
        services.guard()
        return await services.legacy.archive_chat_session(chat_id)

    async def pin_chat_session(self, chat_id, *, pinned):
        return plain(await self.public.pin_session(chat_id, pinned))

    async def delete_chat_session(self, chat_id):
        return await self.public.delete_session(chat_id)

    async def toast(self, message, *, kind):
        self.public._services.guard()
        await self.public._services.legacy.toast(message, kind=kind)

    async def notify(self, *, title, body):
        await self.public.notify(body, title=title)


class CapabilityStorage:  # pylint: disable=protected-access
    def __init__(self, storage):
        self.storage = storage

    async def get(self, key):
        return await self.storage.aread_json(key)

    async def set(self, key, value):
        await self.storage.awrite_json(key, value)

    async def delete(self, key):
        await self.storage.adelete(key)

    async def keys(self):
        return await self.storage._io(
            lambda: [
                str(path.relative_to(self.storage._root))
                for path in self.storage._root.rglob("*")
                if path.is_file() and not path.is_symlink()
            ],
        )


def _summary(value):
    if value is None:
        raise SDKError(
            "Session not found in this app, user, channel and workspace",
        )
    return SessionSummary(
        **{
            key: str(item) if key in {"created_at", "updated_at"} else item
            for key, item in value.items()
        },
    )


# Keep related adapter declarations and lifecycle ordering together.
# pylint: disable-next=too-many-public-methods
class Services:  # pylint: disable=protected-access
    def __init__(self, dispatcher, legacy, *, selected_chat=""):
        self.dispatcher = dispatcher
        self.plugin, self.legacy = dispatcher.plugin, legacy
        self.selected_chat = selected_chat
        self._scope = None
        self._cancelled = lambda: False

    def guard(self, *, delegation=False):
        self.plugin._guard()
        if not self.dispatcher.admitted():
            raise StaleContextError("App has been released")
        if (
            not delegation
            and self._scope is not None
            and (
                self._scope.closed or self._scope._closing or self._cancelled()
            )
        ):
            raise StaleContextError(
                "App call has ended; enter for_workspace() for a new call",
            )

    def driver_source(self, protocol, source_id):
        from ._drivers import management_source

        self.guard()
        return management_source(self, protocol, source_id)

    async def workspaces(self):
        self.guard()
        return await self._configured_workspaces()

    async def _configured_workspaces(self):
        from ..config.utils import load_config, load_agent_config
        from ..utils.io_utils import run_sync_io

        self.guard(delegation=True)

        def configured():
            result = []
            for name, profile in load_config().agents.profiles.items():
                config = load_agent_config(name)
                result.append(
                    WorkspaceSummary(
                        name,
                        config.name or name,
                        profile.enabled,
                    ),
                )
            return tuple(result)

        return await run_sync_io(configured)

    @asynccontextmanager
    async def for_workspace(self, workspace_id):
        self.guard(delegation=True)
        available = await self._configured_workspaces()
        if not any(
            item.id == workspace_id and item.enabled for item in available
        ):
            raise SDKAccessError("Workspace is not configured and enabled")
        services = Services(
            self.dispatcher,
            replace(self.legacy, agent_id=workspace_id),
        )
        await services.workspace()
        async with self.plugin._invocation(
            workspace_id=workspace_id,
            session_id="",
        ) as base:
            yield services.context(base)

    def context(self, base):
        from .context import RequestContext

        self._scope = base.resources
        self._cancelled = lambda: base.cancelled
        key = hashlib.sha256(
            (
                f"{self.legacy.app_id}:{self.legacy.user_id}:"
                f"{self.legacy.channel}"
            ).encode(),
        ).hexdigest()
        storage = PluginStorage(
            base.storage._root / "apps" / key,
            self.guard,
            _admission=self.plugin._storage_admission,
            _legacy_sources=base.storage._legacy_sources,
        )
        media_root = base.media._storage._root / "apps" / key
        return AppContext(
            **{
                field.name: getattr(base, field.name)
                for field in fields(base)
                if field.name not in {"storage", "media", "identity"}
            },
            storage=storage,
            media=MediaStore._for_preview(
                PluginStorage(
                    media_root,
                    self.guard,
                    _admission=self.plugin._storage_admission,
                ),
            ),
            app_id=self.legacy.app_id,
            identity=RequestContext(
                base.workspace_id,
                base.session_id,
                self.legacy.channel,
                self.legacy.user_id,
            ),
            user_id=self.legacy.user_id,
            channel=self.legacy.channel,
            _services=self,
        )

    def session_id(self, value):
        namespace = f"pawapp:{self.legacy.app_id}"
        identity = hashlib.sha256(
            f"{self.legacy.user_id}:{self.legacy.channel}".encode(),
        ).hexdigest()
        owned = f"{namespace}:scope:{identity}"
        if value is None or value == namespace:
            return owned
        if value == owned or value.startswith(owned + ":"):
            return value
        if value.startswith("pawapp:"):
            if not value.startswith(namespace + ":"):
                raise SDKError("Session belongs to another app")
            value = value[len(namespace) + 1 :]
            if value.startswith("scope:"):
                raise SDKError("Session belongs to another user or channel")
        return f"{owned}:{value}"

    async def workspace(self):
        self.guard()
        workspace = await self.legacy._get_workspace()
        if workspace is None:
            raise SDKError("Workspace is unavailable")
        return workspace

    def _owns_session(self, chat, namespace):
        return self.legacy._owns_chat_spec(chat) and (
            chat.session_id == namespace
            or chat.session_id.startswith(namespace + ":")
        )

    async def sessions(self):
        self.guard()
        await self.legacy.ensure_chat_session(self.session_id(None))
        workspace = await self.workspace()
        chats = await workspace.chat_manager.list_chats(
            user_id=self.legacy.user_id,
            channel=self.legacy.channel,
            archived=False,
        )
        namespace = self.session_id(None)
        return tuple(
            _summary(self.legacy._chat_session_payload(chat))
            for chat in sorted(
                chats,
                key=lambda item: (item.pinned, item.updated_at),
                reverse=True,
            )
            if self._owns_session(chat, namespace)
        )

    async def create_session(self, name):
        from uuid import uuid4

        self.guard()
        return _summary(
            await self.legacy.ensure_chat_session(
                self.session_id(f"dialogue:{uuid4()}"),
                name=name,
            ),
        )

    async def inject(self, chat_id, content, event_id):
        from ..runtime.session_input import (
            MAX_NOTICE_BYTES,
            ExternalNotice,
            InputSource,
            SessionInput,
        )

        self.guard()
        if (
            not isinstance(event_id, str)
            or len(event_id) > 128
            or not event_id.strip()
        ):
            raise SDKError("An event ID of 1–128 characters is required")
        if isinstance(content, str) and len(content) > MAX_NOTICE_BYTES:
            raise SDKError("input_too_large")
        if not isinstance(content, str) or not content.strip():
            raise SDKError("Expected non-empty reference text")
        workspace = await self.workspace()
        chat = await workspace.chat_manager.get_chat(chat_id)
        self.guard()
        if chat is None or not self._owns_session(chat, self.session_id(None)):
            raise SDKAccessError("Session belongs to another app identity")
        dispatcher = self.dispatcher
        owns = self.legacy._owns_chat_spec

        def authorized(current):
            # The app registration outlives the HTTP call that delivered data.
            dispatcher.plugin._guard()
            return (
                dispatcher.admitted()
                and current.session_id == source.conversation
                and owns(current)
                and not current.archived
            )

        source = InputSource(
            channel="plugin",
            account=self.plugin.plugin_id,
            generation=str(self.plugin.generation),
            actor=self.legacy.app_id,
            sender=self.plugin.plugin_id,
            session_user=chat.user_id,
            conversation=chat.session_id,
            event_ids=(event_id,),
        )
        envelope = SessionInput.for_notice(
            chat.id,
            source,
            ExternalNotice(topic="context", data=content),
        )
        dispatcher.notice_registries[
            workspace.sessions
        ] = source.channel_principal
        receipt = await workspace.deliver(envelope, context_grant=authorized)
        return receipt.model_dump(
            include={
                "session_id",
                "input_id",
                "run_id",
                "status",
                "reason",
                "disposition",
                "guarantee",
            },
        )

    async def rename_session(self, chat_id, name):
        self.guard()
        return _summary(
            await self.legacy.rename_chat_session(chat_id, name=name),
        )

    async def archive_session(self, chat_id):
        self.guard()
        return await self.legacy.archive_chat_session(chat_id) is not None

    async def pin_session(self, chat_id, pinned):
        self.guard()
        return _summary(
            await self.legacy.pin_chat_session(chat_id, pinned=pinned),
        )

    async def delete_session(self, chat_id):
        self.guard()
        return bool(await self.legacy.delete_chat_session(chat_id))

    async def history(self, session_id):
        self.guard()
        sid = self.session_id(session_id)
        return tuple(
            _message(item)
            for item in await self.legacy.get_session_history(sid)
        )

    async def selected_conversation(self):
        from ..app.auth import owns_default_console_chat

        self.guard()
        if not self.selected_chat:
            raise SDKAccessError(
                "No main conversation was selected for this operation",
            )
        workspace = await self.workspace()
        chat = await workspace.chat_manager.get_chat(self.selected_chat)
        if (
            chat is None
            or chat.channel != self.legacy.channel
            or chat.session_id.startswith("pawapp:")
            or (
                chat.user_id != self.legacy.user_id
                and not (
                    chat.channel == "console"
                    and chat.user_id == "default"
                    and owns_default_console_chat(self.legacy.user_id)
                )
            )
        ):
            raise SDKAccessError(
                "Selected conversation is outside this caller's scope",
            )
        return workspace, chat

    async def _owned_chat(self, run_id):
        workspace = await self.workspace()
        chat = await workspace.chat_manager.get_chat(run_id)
        if chat is None or not self.legacy._owns_chat_spec(chat):
            raise SDKAccessError(
                "Task/session does not belong to this app scope",
            )
        return workspace, chat

    def _agent_request(self, request, sid):
        from ..schemas import AgentRequest

        text = request.text
        if request.skill:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", request.skill):
                raise SDKError("Skill must be a registered skill name")
            text = f"/{request.skill} {text}"
        return AgentRequest(
            input=[
                {"role": "user", "content": [{"type": "text", "text": text}]},
            ],
            session_id=sid,
            user_id=self.legacy.user_id,
            channel=self.legacy.channel,
            agent_id=self.legacy.agent_id,
            request_id=request.request_id,
            request_context={"app_id": self.legacy.app_id},
        )

    async def _produce_chat(self, envelope):
        from ..config.context import current_workspace_dir, current_session_id

        workspace = await self.workspace()
        sid = envelope.session_id
        if await self.legacy.ensure_chat_session(sid) is None:
            raise SDKError("Chat session service is unavailable")
        async with self.plugin._invocation(
            workspace_id=self.legacy.agent_id,
            session_id=sid,
        ):
            workspace_token = current_workspace_dir.set(
                workspace.workspace_dir,
            )
            session_token = current_session_id.set(sid)
            try:
                stream = workspace.stream_query(envelope)
                async with aclosing(stream):
                    async for event in stream:
                        yield chat_event(event)
            finally:
                current_session_id.reset(session_token)
                current_workspace_dir.reset(workspace_token)

    def chat_stream(self, request):
        self.guard()
        if isinstance(request, str):
            request = ChatRequest(request)
        if not isinstance(request, ChatRequest):
            raise SDKError("chat_stream requires ChatRequest or text")
        return self._chat_stream(
            self._agent_request(request, self.session_id(request.session_id)),
        )

    def _check_stream_wait(self, sid, consumer=None):
        reader = consumer or asyncio.current_task(), self._task_key(sid)
        if reader in self.plugin._app_readers:
            raise SDKError(
                "Finish or close the active chat stream before waiting "
                "for another reply in this session.",
            )
        return reader

    async def _chat_stream(self, envelope):
        # A suspended SDK stream waits for this consumer to read the next
        # event. A synchronous request on the same chat would wait on itself.
        self._check_stream_wait(envelope.session_id)
        stream = self.plugin._managed_stream(
            lambda: self._produce_chat(envelope),
            f"app:{self.legacy.app_id}:chat",
        )
        async with aclosing(stream):
            async for event in stream:
                reader = self._check_stream_wait(envelope.session_id)
                self.plugin._app_readers.add(reader)
                try:
                    yield event
                finally:
                    self.plugin._app_readers.remove(reader)

    # Keep related adapter declarations and lifecycle ordering together.
    # pylint: disable-next=too-many-statements
    async def start_task(self, request):
        if isinstance(request, str):
            request = ChatRequest(request)
        workspace = await self.workspace()
        sid = self.session_id(request.session_id)
        query = self._agent_request(request, sid)
        session = _summary(await self.legacy.ensure_chat_session(sid))
        run_id = session.id
        records = self.plugin._app_tasks
        key = self._task_key(run_id)
        status = TaskSnapshot(
            run_id,
            sid,
            self.legacy.agent_id,
            self.legacy.app_id,
            "running",
        )
        # The accepted run is owned by SessionRegistry and the plugin generation,
        # independently of the HTTP call that requested it.
        worker = Services(self.dispatcher, self.legacy)
        ready = asyncio.Event()
        from ..runtime.turn_context import current_run_streams
        from .sdk import _RunStreams

        activity = self.plugin._instance.activity
        owned = _RunStreams(activity)

        # Keep related adapter declarations and lifecycle ordering together.
        # pylint: disable-next=too-many-branches,too-many-statements
        async def run():
            from ..app.sessions import response_outcome

            # Do not execute author/model code until status persistence and
            # custody registration have both completed.
            stream = worker._chat_stream(query)
            outcome, error = None, ""
            summary, truncated = "", False
            try:
                await ready.wait()
                async for event in stream:
                    outcome = (
                        response_outcome(
                            event.object,
                            event.status,
                            event.attributes.get("error"),
                        )
                        or outcome
                    )
                    if event.output or (
                        event.object == "message"
                        and event.status == "completed"
                    ):
                        text = ChatReply((event,)).text
                        value = text if event.output else summary + text
                        truncated = truncated or len(value) > 65536
                        summary = value[:65536]
            except (asyncio.CancelledError, GeneratorExit):
                outcome = "cancelled"
                raise
            except BaseException as exc:
                outcome, error = "failed", str(exc)
                raise
            finally:
                owned.closing = True
                try:
                    await stream.aclose()
                except asyncio.CancelledError:
                    outcome = "cancelled"
                except Exception as exc:
                    outcome, error = "failed", str(exc)

                def record_error(exc):
                    nonlocal error
                    error = f"Run cleanup has not finished: {exc}"
                    record.publish(replace(status, error=error))

                if await owned.close(record_error):
                    outcome = "cancelled"
                if outcome is None:
                    outcome, error = (
                        "failed",
                        "Stream ended without a response terminal",
                    )
                terminal = replace(
                    status,
                    status=outcome,
                    error=error,
                    result=summary,
                    result_truncated=truncated,
                )
                terminal = await persist(terminal)
            return terminal.status

        async def persist(terminal):
            from ..utils.io_utils import run_async_to_completion

            # Only terminal storage may enter a retiring plugin generation.
            saving = asyncio.create_task(
                self._finish_task(run_id, work, terminal),
            )
            activity.retain_cleanup(saving)
            return await run_async_to_completion(saving)

        async def produce(_payload):
            from ..schemas import Event

            try:
                if activity.blocked:
                    outcome = "cancelled"
                    await persist(replace(status, status=outcome))
                else:
                    with self.plugin._admission():
                        token = current_run_streams.set(owned)
                        try:
                            outcome = await run()
                        finally:
                            owned.closing = True
                            current_run_streams.reset(token)
            finally:
                finished()
            yield Event(object="response", status=outcome)

        from .custody import TASK_STOP_SECONDS
        from ..app.sessions.runtime import (
            RunRequest,
            foreground_tool_cancellation,
        )
        from ..runtime.session_input import SessionInput
        from ..tool_calls import CancelReason

        async def discard(outcome, receipt):
            try:
                if receipt.status == "failed":
                    outcome = "failed"
                await persist(
                    replace(
                        status,
                        status=outcome,
                        error=receipt.reason or "",
                    ),
                )
            finally:
                finished()

        envelope = SessionInput.from_request(run_id, query)
        envelope.intent = "follow_up"
        work = RunRequest(
            query,
            produce,
            owner=workspace,
            envelope=envelope,
            notices_only=workspace.config.backend == "qwenpaw",
            discard=discard,
            replayable=False,
            cancel_tools=foreground_tool_cancellation(
                self.legacy._app_services,
                workspace,
                sid,
            ),
        )

        async def cleanup():
            await asyncio.wait_for(
                workspace.sessions.cancel_work(work, CancelReason.SHUTDOWN),
                TASK_STOP_SECONDS,
            )

        def finished():
            handle.closed = True
            if handle in self.plugin.resources._handles:
                self.plugin.resources._handles.remove(handle)

        record = _TaskRecord(status, work)
        handle = self.plugin.resources._defer(cleanup, f"app task:{run_id}")
        try:
            async with self._task_lock(run_id):
                current = records.get(key)
                if current and current.work is not None:
                    finished()
                    return current.snapshot
                receipt, _ = await workspace.sessions.admit(
                    work,
                    resolve_chat=workspace.chat_manager.get_chat,
                )
                if receipt.disposition == "rejected":
                    raise SDKError(f"Task admission failed: {receipt.reason}")
                await self.plugin.storage.awrite_json(
                    self._task_file(run_id),
                    plain(status),
                )
                records[key] = record
                ready.set()
        except BaseException:
            await handle.close()
            finished()
            raise
        return status

    def _task_lock(self, run_id):
        # Each HTTP request has its own Services; locks belong to the plugin
        # generation and survive while any start/read/finalizer uses the run.
        name = self._task_file(run_id)
        return self.plugin._app_task_locks.setdefault(name, asyncio.Lock())

    async def _finish_task(self, run_id, work, terminal):
        key = self._task_key(run_id)
        records = self.plugin._app_tasks
        async with self._task_lock(run_id):
            current = records.get(key)
            if current is None or current.work is not work:
                return terminal
            try:
                await self.plugin.storage.awrite_json(
                    self._task_file(run_id),
                    plain(terminal),
                )
            except Exception as exc:
                terminal = replace(
                    terminal,
                    status="failed",
                    error=f"Task status could not be saved: {exc}",
                )
                current.work = None
                # Preserve the failure in memory if the diagnostic also
                # cannot be persisted, so callers can still inspect it.
                try:
                    await self.plugin.storage.awrite_json(
                        self._task_file(run_id),
                        plain(terminal),
                    )
                except Exception as retry_error:
                    self.plugin._instance.add_diagnostic(str(retry_error))
                else:
                    records.pop(key, None)
            else:
                records.pop(key, None)
            current.publish(terminal)
        return terminal

    def _task_key(self, run_id):
        return (
            self.legacy.app_id,
            self.legacy.agent_id,
            self.legacy.user_id,
            self.legacy.channel,
            run_id,
        )

    def _task_file(self, run_id):
        owner = json.dumps(self._task_key(run_id)).encode()
        return "sdk-task-status/" + hashlib.sha256(owner).hexdigest() + ".json"

    async def task(self, run_id):
        return (await self._task_record(run_id)).snapshot

    async def _task_record(self, run_id):
        _, chat = await self._owned_chat(run_id)
        async with self._task_lock(run_id):
            key = self._task_key(run_id)
            current = self.plugin._app_tasks.get(key)
            if current is not None:
                return current
            value = await self.plugin.storage.aread_json(
                self._task_file(run_id),
            )
            if value:
                saved = TaskSnapshot(**value)
                if saved.status == "running":
                    saved = replace(
                        saved,
                        status="interrupted",
                        error="Run ended without a recorded terminal state",
                    )
                    await self.plugin.storage.awrite_json(
                        self._task_file(run_id),
                        plain(saved),
                    )
            else:
                saved = TaskSnapshot(
                    run_id,
                    chat.session_id,
                    self.legacy.agent_id,
                    self.legacy.app_id,
                    "idle",
                )
            return _TaskRecord(saved)

    async def task_stream(self, run_id):
        consumer = asyncio.current_task()

        async def snapshots():
            async with self.plugin._invocation(
                workspace_id=self.legacy.agent_id,
                session_id=self.session_id(None),
            ):
                record = await self._task_record(run_id)
                # The address can acquire another task while this reader
                # is suspended. Stay subscribed to the original submission.
                while True:
                    snapshot, changed = record.snapshot, record.changed
                    yield snapshot
                    if snapshot.status != "running":
                        return
                    if not changed.is_set() and record.work is not None:
                        self._check_stream_wait(snapshot.session_id, consumer)
                        record.work.owner.sessions.check_wait_target(run_id)
                    await changed.wait()

        stream = self.plugin._managed_stream(
            snapshots,
            "app task subscription",
        )
        async with aclosing(stream):
            async for snapshot in stream:
                yield snapshot

    async def cancel_task(self, run_id, timeout):
        from ..tool_calls import CancelReason

        # The same chat may already have a new task when authorization returns.
        record = self.plugin._app_tasks.get(self._task_key(run_id))
        work = record.work if record else None
        workspace, _ = await self._owned_chat(run_id)
        if work is None:
            return CancelResult(False, True)
        task = self.plugin.resources.task(
            workspace.sessions.cancel_work(work, CancelReason.USER),
            f"cancel app task:{run_id}",
        )
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done:
            return CancelResult(True, False, True)
        return CancelResult(task.result(), True)

    def _owns_approval(self, pending):
        return (
            pending.agent_id == self.legacy.agent_id
            and pending.owner_agent_id == self.legacy.agent_id
            and pending.user_id == self.legacy.user_id
            and pending.channel == self.legacy.channel
            and self.legacy.is_app_session_id(pending.session_id)
            and self.legacy.is_app_session_id(pending.root_session_id)
        )

    async def approvals(self, session_id):
        from ..app.approvals import get_approval_service

        self.guard()
        sid = self.session_id(session_id)
        pending = await get_approval_service().list_pending_by_session(sid)
        return tuple(
            approval_snapshot(item)
            for item in pending
            if self._owns_approval(item)
        )

    async def resolve_approval(self, request_id, approved, scope):
        from ..app.approvals import get_approval_service
        from ..app.approvals.service import ApprovalActor
        from ..security.tool_guard.approval import (
            ApprovalDecision,
            ApprovalScope,
        )

        self.guard()
        if not isinstance(approved, bool):
            raise SDKError("Approval decision must be a boolean")
        service = get_approval_service()
        pending = await service.get_request(request_id)
        if pending is None or not self._owns_approval(pending):
            raise SDKAccessError("Approval does not belong to this app scope")
        if scope not in {"exact", "similar"}:
            raise SDKError("Approval scope must be exact or similar")
        actor = ApprovalActor(
            pending.session_id,
            pending.root_session_id,
            self.legacy.user_id,
            self.legacy.channel,
            self.legacy.agent_id,
        )
        result = await service.resolve_request(
            request_id,
            ApprovalDecision.APPROVED if approved else ApprovalDecision.DENIED,
            scope=ApprovalScope(scope),
            actor=actor,
        )
        return result is not None

    async def request_approval(self, name, session_id, summary, timeout):
        from ..app.approvals import get_approval_service
        from ..app.approvals.service import ApprovalIdentityPolicy
        from ..app.approvals.models import ApprovalRequestSummary
        from ..security.tool_guard.approval import ApprovalDecision

        self.guard()
        sid = self.session_id(session_id)
        service = get_approval_service()
        pending = await service.create_pending_summary(
            session_id=sid,
            root_session_id=sid,
            owner_agent_id=self.legacy.agent_id,
            agent_id=self.legacy.agent_id,
            user_id=self.legacy.user_id,
            channel=self.legacy.channel,
            summary=ApprovalRequestSummary(
                "sdk_app",
                name,
                result_summary=summary,
            ),
            extra={"app_id": self.legacy.app_id},
            timeout_seconds=timeout,
            identity_policy=ApprovalIdentityPolicy.EXACT_REQUESTER,
        )
        decision = await service.wait_for_owned_approval(pending)
        return decision == ApprovalDecision.APPROVED

    async def notify(self, message, title, level):
        self.guard()
        await self.legacy.toast(message, kind=level)
        await self.legacy.notify(
            channels=[self.legacy.channel],
            title=title,
            body=message,
        )


class AppDispatcher:  # pylint: disable=protected-access
    """Private owned bridge for host compatibility routes, never an SDK API."""

    def __init__(self, plugin, app, admitted):
        self.plugin = plugin
        self.generation = plugin.generation
        self.app_id = app.app_id
        self.admitted = admitted
        self.notice_registries = weakref.WeakKeyDictionary()
        self.routes = {
            (method, path): handler
            for path, methods, handler, _body_mode, _limit in app._routes
            for method in methods
        }

    async def revoke_notices(self):
        for sessions, principal in self.notice_registries.items():
            sessions.discard_owned_notices(None, principal)
        self.notice_registries.clear()

    @asynccontextmanager
    async def scope(self, legacy, *, selected_chat=""):
        self.plugin._guard()
        if not self.admitted():
            raise StaleContextError("App has been released")
        if legacy.app_id != self.app_id:
            raise SDKAccessError("App identity does not match")
        async with self.plugin._invocation(
            workspace_id=legacy.agent_id,
            session_id="",
        ) as base:
            services = Services(
                self,
                legacy,
                selected_chat=selected_chat,
            )
            yield services.context(base)

    async def dispatch(self, legacy, request):
        handler = self.routes.get((request.method, request.path))
        if handler is None:
            raise SDKAccessError("App route is unavailable")
        async with self.scope(legacy) as context:
            result = await self.plugin._call(handler, context, request)
            return (
                result
                if isinstance(result, HttpResponse)
                else HttpResponse(
                    result,
                )
            )


# Keep related adapter declarations and lifecycle ordering together.
# pylint: disable-next=too-many-statements
def register(plugin, app):
    # This host adapter bridges SDK contracts to private runtime services.
    # pylint: disable=protected-access
    from fastapi import APIRouter, Request, WebSocket as NativeWebSocket
    from fastapi.routing import APIRoute
    from starlette.responses import (
        JSONResponse,
        Response,
        StreamingResponse as NativeStream,
    )
    from ..pawapp.deps import get_scoped_ctx

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", app.app_id):
        raise SDKError(
            "App ID must contain only letters, digits, "
            "underscores and hyphens",
        )
    plugin._guard()
    if getattr(plugin, "_app_registered", False):
        raise SDKError("One PawApp may be registered per plugin")
    plugin._app_registered = True
    plugin._app_tasks = {}
    plugin._app_readers = set()
    plugin._app_task_locks = weakref.WeakValueDictionary()
    admitted = True
    current = ContextVar(f"sdk_app:{plugin.plugin_id}:{app.app_id}")
    dispatcher = AppDispatcher(plugin, app, lambda: admitted)
    plugin._instance.record_runtime(
        f"app:{app.app_id}:notices",
        dispatcher.revoke_notices,
        kind="custody",
    )

    @asynccontextmanager
    async def scope(connection):
        if not admitted:
            raise StaleContextError("App has been released")
        connection.state.app_id = app.app_id
        identity_request = (
            connection
            if isinstance(connection, Request)
            else Request({**connection.scope, "type": "http"})
        )
        legacy = await get_scoped_ctx(identity_request)
        async with dispatcher.scope(
            legacy,
            selected_chat=identity_request.headers.get("X-Chat-Id", ""),
        ) as public:
            token = current.set(public)
            try:
                yield public
            finally:
                current.reset(token)

    class Route(APIRoute):
        async def handle(self, asgi_scope, receive, send):
            # FastAPI can rebuild request handlers for included routers. Own
            # the dispatch boundary, including the response body's lifetime.
            async with scope(Request(asgi_scope, receive=receive)):
                await super().handle(asgi_scope, receive, send)

    router = APIRouter(route_class=Route)

    def add_route(path, methods, handler, body_mode="bytes", limit=None):
        async def endpoint(request: Request):
            from ._http import request_body, file_response, invoke

            public = await request_body(
                request,
                body_mode,
                limit,
                current.get().resources,
            )
            try:
                result = await invoke(
                    request,
                    lambda: plugin._call(handler, current.get(), public),
                )
                if isinstance(result, FileResponse):
                    return await file_response(current.get(), result)
            except SDKAccessError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=403)
            if isinstance(result, StreamingResponse):

                async def body():
                    try:
                        async for chunk in result.stream:
                            yield chunk
                    finally:
                        close = getattr(result.stream, "aclose", None)
                        if close:
                            await close()

                return NativeStream(
                    body(),
                    status_code=result.status,
                    headers=dict(result.headers),
                    media_type=result.media_type,
                )
            if not isinstance(result, HttpResponse):
                result = HttpResponse(result)
            if isinstance(result.body, (bytes, str)):
                return Response(
                    result.body,
                    status_code=result.status,
                    headers=dict(result.headers),
                    media_type=result.media_type or "text/plain",
                )
            return JSONResponse(
                plain(result.body),
                status_code=result.status,
                headers=dict(result.headers),
            )

        endpoint.__name__ = f"{app.app_id}_{len(router.routes)}"
        router.add_api_route(path, endpoint, methods=list(methods))

    for path, methods, handler, body_mode, limit in app._routes:
        add_route(path, methods, handler, body_mode, limit)

    async def capabilities(_context, _request):
        from .sdk_version import SDK_VERSION

        return {
            "sdk_version": SDK_VERSION,
            "app_id": app.app_id,
            "capabilities": [
                "http",
                "websocket",
                *(
                    [
                        "chat",
                        "sessions",
                        "storage",
                        "tasks",
                        "approvals",
                        "checkpoints",
                    ]
                    if app._standard
                    else []
                ),
            ],
        }

    add_route("/.sdk", ("GET",), capabilities)
    for path, handler in app._websockets:

        def websocket_endpoint(callback):
            async def endpoint(connection: NativeWebSocket):
                from ..app.auth import AuthMiddleware, verify_token
                from starlette.websockets import WebSocketState

                identity = Request(
                    {**connection.scope, "type": "http", "method": "GET"},
                )
                if not AuthMiddleware._should_skip_auth(identity):
                    token = AuthMiddleware._extract_token(identity)
                    user = verify_token(token) if token else None
                    if user is None:
                        await connection.close(code=4401)
                        return
                    connection.state.user = user
                async with scope(connection) as public:
                    await connection.accept()
                    try:
                        await plugin._call(
                            callback,
                            public,
                            WebSocket(connection),
                        )
                    finally:
                        if (
                            connection.application_state
                            is not WebSocketState.DISCONNECTED
                        ):
                            await connection.close()

            return endpoint

        router.add_api_websocket_route(path, websocket_endpoint(handler))

    if app._standard:
        from ..pawapp.app import _build_capability_router
        from ._checkpoints import http_handler

        for action, path in (
            ("timeline", "/checkpoints/timeline"),
            ("snapshot", "/checkpoints/snapshot"),
            ("preview", "/checkpoints/restore/preview"),
            ("restore", "/checkpoints/restore"),
        ):
            add_route(
                path,
                ("GET",) if action == "timeline" else ("POST",),
                http_handler(action),
                limit=64 * 1024,
            )

        async def capability_context():
            return CapabilityContext(current.get())

        router.include_router(
            _build_capability_router(
                capability_context,
                route_class=Route,
                encode=wire_event,
                managed_stream=True,
            ),
        )

        async def start_task(ctx, request):
            payload = request.json()
            return await ctx.start_task(
                ChatRequest(
                    payload["message"],
                    payload.get("session_id"),
                    payload.get("skill"),
                    payload.get("request_id"),
                ),
            )

        async def task(ctx, request):
            return await ctx.task(request.path_params["run_id"])

        async def task_stream(ctx, request):
            # Authorize before sending successful SSE headers.
            await ctx.task(request.path_params["run_id"])

            async def events():
                stream = ctx.task_stream(request.path_params["run_id"])
                try:
                    async for item in stream:
                        yield "data: " + json.dumps(
                            plain(item),
                            ensure_ascii=False,
                        ) + "\n\n"
                finally:
                    await stream.aclose()

            return StreamingResponse(events())

        async def cancel(ctx, request):
            return await ctx.cancel_task(request.path_params["run_id"])

        async def approvals(ctx, request):
            return {
                "approvals": await ctx.approvals(
                    request.query.get("session_id", ""),
                ),
            }

        async def resolve(ctx, request):
            from fastapi import HTTPException

            payload = request.json()
            if not isinstance(payload.get("approved"), bool):
                raise HTTPException(422, "approved must be a boolean")
            return {
                "resolved": await ctx.resolve_approval(
                    request.path_params["request_id"],
                    approved=payload["approved"],
                    scope=payload.get("scope", "exact"),
                ),
            }

        for path, methods, handler in (
            ("/tasks", ("POST",), start_task),
            ("/tasks/{run_id}", ("GET",), task),
            ("/tasks/{run_id}/stream", ("GET",), task_stream),
            ("/tasks/{run_id}/cancel", ("POST",), cancel),
            ("/approvals", ("GET",), approvals),
            ("/approvals/{request_id}", ("POST",), resolve),
        ):
            add_route(path, methods, handler)

    from ..pawapp import PawApp as HostPawApp

    native_app = HostPawApp(name=app.name, app_id=app.app_id)
    from starlette.requests import HTTPConnection

    async def inject_app_id(connection: HTTPConnection):
        connection.state.app_id = app.app_id

    native_app._sdk_app_id_injector = inject_app_id
    native_app.include_router(router)
    handle = plugin._register_contribution(native_app.register, plugin._api)
    registry = plugin._api._registry
    if not hasattr(registry, "_app_dispatchers"):
        registry._app_dispatchers = {}
    registry._app_dispatchers[app.app_id] = dispatcher
    from .resources import Registration

    async def release():
        nonlocal admitted
        admitted = False
        await dispatcher.revoke_notices()
        if registry._app_dispatchers.get(app.app_id) is dispatcher:
            registry._app_dispatchers.pop(app.app_id, None)
        await handle.close()

    return Registration(
        release,
        owner=plugin.resources.owner,
        description=f"app:{app.app_id}",
        _bounded=False,
    )
