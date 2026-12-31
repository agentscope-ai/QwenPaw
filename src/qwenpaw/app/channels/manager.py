# -*- coding: utf-8 -*-
# pylint: disable=protected-access
# ChannelManager is the framework owner of BaseChannel and must call
# _is_native_payload and _consume_one_request as part of the contract.

from __future__ import annotations

import asyncio
from collections.abc import Collection
import inspect
import logging
import hashlib
import os
import time
from copy import deepcopy
from dataclasses import dataclass, field, replace
from itertools import groupby
from pathlib import Path
from types import SimpleNamespace
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    TYPE_CHECKING,
)

from .base import BaseChannel, ContentType, ProcessHandler, TextContent
from .config_apply import (
    CHANNEL_CONFIG_DRAIN_WAIT_TIMEOUT,
    CHANNEL_DRAIN_POLL_INTERVAL,
    CHANNEL_FORCE_CANCEL_GRACE_TIMEOUT,
    CHANNEL_FORCE_POST_STOP_TIMEOUT,
    ChannelApplyStatus,
    canonicalize_channel_config,
    canonicalize_channels_map,
    classify_channel_change,
)
from .input_capacity import IngressItem, receiving_batch
from .renderer import ChannelDisplayConfig
from .isolated_proxy import IsolatedChannelProxy
from .command_registry import CommandRegistry
from .registry import get_channel_registry
from .unified_queue_manager import EnqueueResult, UnifiedQueueManager
from .wechat_auth_custody import release_wechat_auth, reserve_wechat_auth
from ...config import get_available_channels
from ...runtime.session_input import InputReceipt
from ...tool_calls import CancelReason

if TYPE_CHECKING:
    from ...plugins.workspace_projector import ChannelStartupBatch
    from ...config.config import Config

logger = logging.getLogger(__name__)

# A channel that overrides ``send_event`` with the older four-argument form
# rejects the ``dispatched`` keyword. Probing is memoised per class so the
# dispatch path does not pay for it on every event.
_DISPATCHED_SUPPORT: Dict[type, bool] = {}


def _accepts_dispatched(channel: Any) -> bool:
    """Return whether *channel*'s ``send_event`` declares ``dispatched``."""
    cls = type(channel)
    cached = _DISPATCHED_SUPPORT.get(cls)
    if cached is not None:
        return cached
    handler = getattr(cls, "send_event", None)
    if handler is None:
        _DISPATCHED_SUPPORT[cls] = False
        return False
    try:
        parameters = inspect.signature(handler).parameters
    except (TypeError, ValueError):
        parameters = {}
    # A channel that forwards ``**kwargs`` to ``BaseChannel.send_event``
    # accepts the mapping just as one that names it, and it still dedupes
    # per turn. Only a signature that can accept neither is left out.
    accepts = "dispatched" in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )
    _DISPATCHED_SUPPORT[cls] = accepts
    return accepts


# Callback when user reply was sent: (channel, user_id, session_id)
OnLastDispatch = Optional[Callable[[str, str, str], Awaitable[None]]]

# Default max size per channel queue
_CHANNEL_QUEUE_MAXSIZE = 1000
_CHANNEL_START_STOP_TIMEOUT = 3.0
_CHANNEL_DRAIN_TIMEOUT = 5.0


@dataclass(frozen=True)
class ChannelHandle:
    """Opaque start result. Today the live object is a ``BaseChannel``."""

    key: str
    channel: Any
    manager: Any = None


@dataclass
class StopReceipt:
    """Result of ``ChannelManager.stop_one``."""

    key: str
    stopped: bool
    detail: str = ""
    instance_id: str | None = None
    generation: int | None = None
    exited: bool | None = None
    returncode: int | None = None
    forced: bool = False
    residual: tuple[str, ...] = ()
    recovered_crash: bool = False


@dataclass(frozen=True)
class OwnedQueuePayload:
    channel: BaseChannel
    instance_id: str
    generation: int
    payload: Any


@dataclass
class _ChannelTargetState:
    """Single-owner lifecycle record for one workspace channel target."""

    key: str
    status: str = f"pending"
    stage: str = f"registered"
    handle: ChannelHandle | None = None
    task: asyncio.Task[ChannelHandle] | None = None
    error: str | None = None
    reason_code: str | None = None
    failure_stage: str | None = None
    generation: int | None = None
    started_at: float | None = None
    cold_start: bool = False
    config_snapshot: dict[str, Any] | None = None
    deadline: float | None = None
    prepare_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return safe observable status for diagnostics and APIs."""
        elapsed_ms = None
        if self.started_at is not None and self.status in {
            f"pending",
            f"starting",
        }:
            try:
                elapsed_ms = round(
                    (asyncio.get_running_loop().time() - self.started_at)
                    * 1000,
                )
            except RuntimeError:
                elapsed_ms = None
        return {
            f"channel": self.key,
            f"worker_state": self.status,
            f"stage": self.stage,
            f"generation": self.generation,
            f"error": self.error,
            f"reason_code": self.reason_code,
            f"failure_stage": self.failure_stage,
            f"startup_elapsed_ms": elapsed_ms,
        }


@dataclass
class _PendingChannelTarget:
    """Coalesced target configuration for one background channel apply."""

    key: str
    target_cfg: dict[str, Any]
    workspace_config: Any
    show_tool_details: bool | None
    deadline: float
    deadline_epoch: float
    wait_budget: float = CHANNEL_CONFIG_DRAIN_WAIT_TIMEOUT
    revision: int = 1
    phase: str = "waiting_drain"
    wake: asyncio.Event = field(default_factory=asyncio.Event)


def runtime_stop_receipt(receipt, handle):
    """Translate Channel evidence at the adapter boundary."""
    from ...plugins.ownership import RuntimeStopReceipt

    channel = handle.channel
    lease = (
        getattr(channel, "_runtime_lease", None)
        if isinstance(channel, IsolatedChannelProxy)
        else None
    )
    if lease is not None:
        # An already released exact lease is safe even if its Manager now
        # holds a successor. A current lease still requires identity proof.
        if lease not in channel._owner_registry.runtime_owners.leases():
            return RuntimeStopReceipt(True, receipt.detail)
        identity_matches = (
            receipt.instance_id == lease.instance_id
            and receipt.generation == lease.generation
        )
    else:
        identity_matches = True
    process_backed = isinstance(channel, IsolatedChannelProxy)
    return RuntimeStopReceipt(
        receipt.stopped and identity_matches,
        receipt.detail,
        exited=receipt.exited is True if process_backed else True,
        returncode=receipt.returncode,
        forced=receipt.forced,
        residual=receipt.residual,
    )


def channel_cfg_for_key(
    workspace_config: Any,
    key: str,
    *,
    raw: bool = False,
) -> Any | None:
    """Return the config section for *key*, or ``None`` if absent."""
    channels = getattr(workspace_config, "channels", None)
    if channels is None:
        return None
    extra = getattr(channels, "__pydantic_extra__", None) or {}
    ch_cfg = (
        channels.get(key)
        if isinstance(channels, dict)
        else getattr(channels, key, None)
    )
    if ch_cfg is None and key in extra:
        ch_cfg = extra[key]
    if ch_cfg is None:
        return None
    if isinstance(ch_cfg, dict) and not raw:
        from ...config.config import BaseChannelConfig

        defaults = BaseChannelConfig().model_dump()
        defaults.update(ch_cfg)
        return SimpleNamespace(**defaults)
    return ch_cfg


def channel_enabled(ch_cfg: Any) -> bool:
    if isinstance(ch_cfg, dict):
        return bool(ch_cfg.get("enabled", False))
    return bool(getattr(ch_cfg, "enabled", False))


def live_channel_managers() -> list[Any]:
    """ChannelManager instances on the current live workspace set."""
    from ...plugins.workspace_projector import default_live_workspaces

    managers: list[Any] = []
    seen: set[int] = set()
    for workspace in default_live_workspaces():
        manager = getattr(workspace, "channel_manager", None)
        if manager is None:
            continue
        ident = id(manager)
        if ident in seen:
            continue
        seen.add(ident)
        managers.append(manager)
    return managers


@dataclass
class _ChannelStartContext:
    """Track the validated inputs until start or cleanup finishes."""

    key: str
    config: Any
    source: str
    config_ref: Any
    config_snapshot: Any
    configured_id: Any
    row: Any
    description: Any
    settings: Any
    settings_snapshot: Any
    workspace_dir: Path | None
    state_root: Any
    working_dir: Path
    environment: dict
    manager_config: Any
    manager_dir: Any
    batch: ChannelStartupBatch | None = None
    workspace_binding: tuple | None = None
    prepared: Any = None
    candidate: Any = None
    execution: Any = None
    identity: Any = None
    owner: Any = None

    @classmethod
    def capture(cls, manager, key, config, source="config", *, batch=None):
        from ... import constant
        from ...plugins.registry import PluginRegistry

        row = PluginRegistry().get_channel_catalog_entry(key)
        directory = manager._workspace_dir
        if directory is None and manager._workspace is not None:
            directory = getattr(manager._workspace, "workspace_dir", None)
        context = cls(
            key,
            config,
            source,
            channel_cfg_for_key(config, key, raw=True),
            deepcopy(channel_cfg_for_key(config, key)),
            getattr(config, "id", None),
            row,
            row.description_record if row else None,
            row.runtime_settings if row else None,
            deepcopy(row.runtime_settings) if row else None,
            Path(directory).expanduser().resolve() if directory else None,
            constant.WORKING_DIR,
            Path.cwd(),
            dict(os.environ),
            manager._workspace_config,
            manager._workspace_dir,
            batch=batch,
        )
        context.validate(manager, initial=True)
        return context

    def bind(self, manager):
        # Synchronous factories permit set_workspace before asynchronous start.
        if self.workspace_binding is None:
            self.workspace_binding = (manager._workspace,)

    def prepare(self):
        return self.description.prepare_proxy_config(
            deepcopy(self.config_snapshot),
            workspace_dir=self.workspace_dir,
            config_source=self.source,
            no_text_debounce=getattr(
                self.config_snapshot,
                "no_text_debounce",
                True,
            ),
            working_dir=self.working_dir,
            legacy_state_dir=self.state_root,
            environment=self.environment,
        )

    def adopt(self, manager, channel):
        self.candidate = channel
        spec = channel._launch_spec
        self.execution = replace(
            spec,
            config=deepcopy(dict(spec.config)),
            runtime_identity=(
                deepcopy(dict(spec.runtime_identity))
                if spec.runtime_identity is not None
                else None
            ),
            private_env=dict(spec.private_env),
        )
        self.identity = channel._identity()
        self.owner = channel._runtime_lease
        manager._start_contexts[channel] = self

    def accept_host_config(self, channel):
        """Follow an approved host-only update without rebinding identity."""
        self.config_ref = channel_cfg_for_key(self.config, self.key, raw=True)
        self.config_snapshot = deepcopy(
            channel_cfg_for_key(self.config, self.key),
        )
        self.execution = replace(
            self.execution,
            config=deepcopy(dict(channel._launch_spec.config)),
        )

    def validate(self, manager, channel=None, *, initial=False):
        from ... import constant
        from ...plugins.registry import PluginRegistry
        from .registry import selected_process_channels

        registry = PluginRegistry()
        row = self.row
        error = (
            "CHANNEL_UNAVAILABLE" if initial else "CHANNEL_PREPARATION_STALE"
        )
        if (
            row is None
            or self.settings is None
            or self.description is None
            or registry.get_channel_catalog_entry(self.key) is not row
            or row.description_record is not self.description
            or row.runtime_settings is not self.settings
            or self.settings != self.settings_snapshot
            or not row.global_enabled
            or not self.settings.allows(self.key)
            or self.key not in selected_process_channels()
            or self.key not in get_available_channels()
            or self.config_ref is None
            or channel_cfg_for_key(self.config, self.key, raw=True)
            is not self.config_ref
            or channel_cfg_for_key(self.config, self.key)
            != self.config_snapshot
            or not channel_enabled(self.config_snapshot)
            or getattr(self.config, "id", None) != self.configured_id
        ):
            raise RuntimeError(error)
        if self.workspace_dir is None:
            raise RuntimeError(
                "WORKSPACE_IDENTITY_REQUIRED" if initial else error,
            )
        directory = manager._workspace_dir
        if directory is None and manager._workspace is not None:
            directory = getattr(manager._workspace, "workspace_dir", None)
        if (
            manager._stopping
            or manager._defer_channel_start
            or (
                self.config is self.manager_config
                and manager._workspace_config is not self.manager_config
            )
            or manager._workspace_dir != self.manager_dir
            or (
                self.workspace_binding is not None
                and manager._workspace is not self.workspace_binding[0]
            )
            or directory is None
            or Path(directory).expanduser().resolve() != self.workspace_dir
            or constant.WORKING_DIR != self.state_root
            or (
                self.prepared is not None
                and self.prepared.description is not self.description
            )
            or not registry.projector.start_allowed(
                "channel",
                self.key,
                row.plugin_id,
                manager._workspace,
                batch=self.batch,
            )
        ):
            raise RuntimeError("CHANNEL_PREPARATION_STALE")
        if channel is not None and (
            channel is not self.candidate
            or manager._start_contexts.get(channel) is not self
            or channel.channel != self.key
            or channel._registration is not row
            or channel._launch_spec != self.execution
            or channel._workspace_dir != self.workspace_dir
            or channel._identity() != self.identity
            or channel._owner_registry is not registry
            or channel._runtime_lease is not self.owner
            or self.owner not in registry.runtime_owners.leases()
            or manager._find_channel(self.key) not in (None, channel)
        ):
            raise RuntimeError("CHANNEL_PREPARATION_STALE")


def instantiate_channel(
    key: str,
    workspace_config: Any,
    *,
    process: ProcessHandler,
    on_last_dispatch: OnLastDispatch = None,
    workspace_dir: Path | None = None,
    config_source: str = "config",
    context=None,
    manager=None,
) -> BaseChannel:
    """Build one channel instance from workspace config (three-gate caller)."""
    from ...plugins.registry import PluginRegistry
    from .registry import selected_process_channels

    plugin_registry = PluginRegistry()
    show_tool_details = getattr(workspace_config, "show_tool_details", None)
    if show_tool_details is None:
        from ...config import load_config

        # Dynamic plugin projection receives an agent profile, whereas initial
        # service construction supplies a merged Config. Keep the root policy
        # in both paths instead of silently enabling hidden tool details.
        show_tool_details = load_config().show_tool_details
    if key in selected_process_channels():
        if context is None or context.prepared is None:
            raise RuntimeError("CHANNEL_PREPARATION_STALE")
        context.validate(manager)
        row = context.row
        ch_cfg = context.config_snapshot
        workspace_dir = context.workspace_dir
        assert workspace_dir is not None
        config_source = context.source
        prepared_config = context.prepared
        instance_id = (
            "channel:"
            + hashlib.sha256(
                (str(Path(workspace_dir).resolve()) + "\0" + key).encode(),
            ).hexdigest()
        )
        from ...plugins.ownership import RuntimeKey, RuntimeStopReceipt

        from ...plugins.channel_config import channel_resource_claims

        identity_claims = channel_resource_claims(
            row.description_record.descriptor.config_schema,
            prepared_config.config,
        )
        if key == "voice":
            from .conflict import get_channel_bot_identity

            identity_claims += tuple(
                ("channel:voice:" + name, value)
                for name, value in (
                    get_channel_bot_identity(key, ch_cfg) or ()
                )
            )
        lease = plugin_registry.runtime_owners.reserve(
            row.plugin_id,
            RuntimeKey("channel", key, str(Path(workspace_dir).resolve())),
            row.description_record.code_root,
            instance_id=instance_id,
            identity_claims=identity_claims,
        )
        settings = row.runtime_settings
        runtime_config = ch_cfg
        connection_timeout = settings.connection_timeout
        try:
            if row.plugin_id == key == "wechat":
                runtime_config = prepared_config.config
            plugin_registry.dependency_usage.bind(lease, row.dependency_token)
            channel = row.description_record.create_proxy(
                process,
                runtime_config,
                python_executable=settings.python_executable,
                support_root=settings.support_root,
                qwenpaw_version=settings.qwenpaw_version,
                dependency_paths=settings.dependency_paths,
                runtime_identity=settings.runtime_identity,
                instance_id=instance_id,
                generation=lease.generation,
                workspace_dir=workspace_dir,
                workspace_id=context.configured_id,
                on_reply_sent=on_last_dispatch,
                display_config=ChannelDisplayConfig.from_config(
                    ch_cfg,
                    show_tool_details=show_tool_details,
                ),
                no_text_debounce=getattr(ch_cfg, "no_text_debounce", True),
                startup_timeout=settings.startup_timeout,
                connection_timeout=connection_timeout,
                shutdown_timeout=settings.shutdown_timeout,
                send_timeout=settings.send_timeout_for(key),
                config_source=config_source,
                prepared_config=prepared_config,
            )
            channel._owner_registry = plugin_registry
            channel.bind_dependency_usage(
                plugin_registry.dependency_usage,
                lease,
            )
            channel._runtime_lease = lease
            channel._wechat_auth_claims = ()
            channel._registration = row
            channel._admission_timeout = settings.admission_timeout
            context.adopt(manager, channel)
        except BaseException:
            evidence = RuntimeStopReceipt(
                True,
                "construction produced no resources",
            )
            plugin_registry.runtime_owners.release(
                lease,
                evidence,
            )
            raise
        return channel
    registry = get_channel_registry()
    ch_cls = registry.get(key)
    if ch_cls is None:
        raise RuntimeError("CHANNEL_UNAVAILABLE")
    ch_cfg = channel_cfg_for_key(workspace_config, key)
    if ch_cfg is None:
        raise RuntimeError(f"No config found for channel '{key}'")
    no_text_debounce = getattr(ch_cfg, "no_text_debounce", True)
    from_config_kwargs: dict[str, Any] = {
        "process": process,
        "config": ch_cfg,
        "on_reply_sent": on_last_dispatch,
        "display_config": ChannelDisplayConfig.from_config(
            ch_cfg,
            show_tool_details=show_tool_details,
        ),
        "no_text_debounce": no_text_debounce,
        "workspace_dir": workspace_dir,
    }
    import inspect

    sig = inspect.signature(ch_cls.from_config)
    if any(
        p.kind == inspect.Parameter.VAR_KEYWORD
        for p in sig.parameters.values()
    ):
        filtered_kwargs = from_config_kwargs
    else:
        filtered_kwargs = {
            k: v for k, v in from_config_kwargs.items() if k in sig.parameters
        }
    return ch_cls.from_config(**filtered_kwargs)


def _split_batch(channel: BaseChannel, batch: List[Any]) -> List[List[Any]]:
    """Merge pending uploads with their caption and admit each command separately."""
    groups: List[List[Any]] = []
    current_identity = None
    for payload in batch:
        if (
            channel._extract_query_from_payload(payload)
            .lstrip()
            .startswith("/")
        ):
            groups.append([payload])
            current_identity = None
            continue
        identity = channel._message_debounce_key(payload)
        if identity == current_identity:
            groups[-1].append(payload)
        else:
            groups.append([payload])
        current_identity = (
            identity if channel._waits_for_caption(payload) else None
        )
    return groups


async def _process_batch(
    ch: BaseChannel,
    batch: List[Any],
) -> InputReceipt | None:
    """Merge if needed and process one payload (native or request)."""
    if ch.channel == "dingtalk" and batch and ch._is_native_payload(batch[0]):
        first = batch[0] if isinstance(batch[0], dict) else {}
        logger.info(
            "manager _process_batch dingtalk: batch_len=%s first_has_sw=%s",
            len(batch),
            bool(first.get("session_webhook")),
        )
    if ch._is_native_payload(batch[0]):
        batch = await ch._prepare_native_batch(batch)
        if not batch:
            return None
        if len(batch) == 1:
            return await ch._consume_one_request(batch[0])
        merged = ch.merge_native_items(batch)
        if ch.channel == "dingtalk" and isinstance(merged, dict):
            logger.info(
                "manager _process_batch dingtalk merged: has_sw=%s",
                bool(merged.get("session_webhook")),
            )
        return await ch._consume_one_request(merged)
    if len(batch) > 1:
        merged = ch.merge_requests(batch)
        if merged is not None:
            return await ch._consume_one_request(merged)
    return await ch.consume_one(batch[0])


async def _process_owned_batch(default_channel, batch, queue):
    """Keep queued process messages on their original owner and generation."""

    def owner(item):
        return (
            (item.channel, item.instance_id, item.generation)
            if isinstance(item, OwnedQueuePayload)
            else (default_channel, None, None)
        )

    arrivals = {}
    payloads = []
    for item in batch:
        if isinstance(item, IngressItem):
            value = item.payload
            raw = (
                value.payload
                if isinstance(value, OwnedQueuePayload)
                else value
            )
            arrivals[id(raw)] = item.received_at
            payloads.append(value)
        else:
            payloads.append(item)

    processed = 0
    for (bound_channel, instance_id, generation), items in groupby(
        payloads,
        key=owner,
    ):
        values = list(items)
        if instance_id is not None:
            identity = bound_channel._identity()
            if (identity.instance_id, identity.generation) != (
                instance_id,
                generation,
            ):
                logger.warning(
                    "Discarding stale queued channel generation",
                )
                continue
            values = [item.payload for item in values]
        route = getattr(bound_channel, "_input_route", None)
        for group in _split_batch(bound_channel, values):
            session_bound = (
                queue is not None
                and route is not None
                and any(route(item) == "session" for item in group)
            )
            release_slot = None
            if session_bound:
                release_slot = queue.transfer_batch(len(group))
            elif queue is not None:
                queue.release_batch(len(group))
            try:
                with receiving_batch(
                    arrivals.get(id(group[-1])),
                    release_slot,
                ):
                    await _process_batch(bound_channel, group)
            except (Exception, asyncio.CancelledError) as exc:
                # A child callback may be cancelled independently of this batch.
                if isinstance(exc, asyncio.CancelledError) and (
                    asyncio.current_task().cancelling()
                ):
                    raise
                logger.error(
                    "Channel input failed: channel=%s (%s)",
                    bound_channel.channel,
                    type(exc).__name__,
                )
            else:
                processed += len(group)
    return processed


async def _complete_queue_batch(channel, batch, queue):
    # Plugin invocation ownership belongs to this request, never to the
    # long-lived queue consumer. Its cancellation must leave that consumer
    # available for the next batch.
    execution = asyncio.create_task(
        _process_owned_batch(channel, batch, queue),
    )
    try:
        return await asyncio.shield(execution)
    except asyncio.CancelledError:
        if not asyncio.current_task().cancelling():
            return None
        # Cancelling the consumer still owns cancellation and cleanup of its
        # request. Repeated cancellation must not interrupt that cleanup.
        if not execution.done() and not execution.cancelling():
            execution.cancel()
        from ...utils.io_utils import run_async_to_completion

        await run_async_to_completion(
            asyncio.gather(execution, return_exceptions=True),
        )
        raise


class ChannelManager:  # pylint: disable=too-many-public-methods
    """Owns queues and consumer loops; channels define how to consume via
    consume_one(). Enqueue via enqueue(channel_id, payload) (thread-safe).
    """

    def __init__(self, channels: List[BaseChannel]):
        self.channels = channels
        self._start_contexts: dict[Any, _ChannelStartContext] = {}
        self._lock = asyncio.Lock()
        self._channel_lifecycle_locks: dict[str, asyncio.Lock] = {}
        self._channel_switch_locks: dict[str, asyncio.Lock] = {}
        self._failed_channels: set[str] = set()
        self._prepared_stop_channels: set[str] = set()
        self._stopping = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._process: ProcessHandler | None = None
        self._on_last_dispatch: OnLastDispatch = None
        self._workspace_dir: Path | None = None
        self._workspace_config: Any = None

        # New unified queue system
        self._command_registry = CommandRegistry(
            control_resolver=self._is_sdk_control,
        )
        self._queue_manager: UnifiedQueueManager | None = None
        self._workspace = None

        # Per-channel locks to prevent concurrent restarts
        self._stopping = False
        self._defer_channel_start = False
        self._paused_channels: set[str] = set()
        self._started_channels: set[int] = set()

        # Track enqueue tasks per channel for isolated draining and shutdown
        self._enqueue_tasks_by_channel: dict[str, set[asyncio.Task]] = {}

        # Per-channel applied config snapshots and background apply state
        self._applied_channel_configs: dict[str, dict[str, Any]] = {}
        self._agent_language: str = "zh"
        self._config_apply_tasks: dict[str, asyncio.Task[None]] = {}
        self._config_apply_targets: dict[str, _PendingChannelTarget] = {}
        self._config_apply_statuses: dict[str, ChannelApplyStatus] = {}
        self._failed_target_configs: dict[str, dict[str, Any]] = {}
        self._channel_targets: dict[str, _ChannelTargetState] = {}
        self._active_switch_tasks: dict[str, set[asyncio.Task[Any]]] = {}
        self._active_restart_tasks: dict[str, asyncio.Task[Any]] = {}

        for channel in channels:
            self._attach_runtime(channel)

    @property
    def _enqueue_tasks(self) -> set[asyncio.Task]:
        """Union of all active enqueue tasks across channels."""
        tasks: set[asyncio.Task] = set()
        for bucket in self._enqueue_tasks_by_channel.values():
            tasks.update(bucket)
        return tasks

    def _channel_handle(self, channel) -> ChannelHandle:
        handle = channel.__dict__.get("_manager_handle")
        if not isinstance(handle, ChannelHandle) or handle.manager is not self:
            handle = ChannelHandle(channel.channel, channel, self)
            channel._manager_handle = handle
        return handle

    def _attach_runtime(self, channel):
        handle = self._channel_handle(channel)
        if not isinstance(channel, IsolatedChannelProxy):
            return
        lease = getattr(channel, "_runtime_lease", None)
        if lease is None:
            return

        async def stop():
            receipt = await self.stop_one(channel.channel, expected=handle)
            return runtime_stop_receipt(receipt, handle)

        channel._owner_registry.runtime_owners.attach(
            lease,
            stop,
            resource=channel,
        )
        ingress = getattr(
            channel._owner_registry,
            "channel_ingress_service",
            None,
        )
        if ingress is not None:
            ingress.attach(channel)

    def _sync_projector_binding(
        self,
        key: str,
        old: BaseChannel | None,
        new: BaseChannel | None,
    ) -> None:
        from ...plugins.registry import PluginRegistry

        registry = PluginRegistry()
        row = registry.get_channel_registration(key)
        if self._workspace is None or row is None:
            return
        if old is not None and new is not None:
            replaced = registry.projector.replace_binding(
                "channel",
                key,
                row.plugin_id,
                self._workspace,
                expected=self._channel_handle(old),
                token=self._channel_handle(new),
            )
            if not replaced:
                registry.projector.bind_workspace_token(
                    "channel",
                    key,
                    row.plugin_id,
                    self._workspace,
                    token=self._channel_handle(new),
                )
        elif old is None and new is not None:
            registry.projector.bind_workspace_token(
                "channel",
                key,
                row.plugin_id,
                self._workspace,
                token=self._channel_handle(new),
            )
        elif old is not None and new is None:
            registry.projector.clear_workspace_binding(
                "channel",
                key,
                row.plugin_id,
                self._workspace,
                expected=self._channel_handle(old),
            )

    def _is_sdk_control(self, query: str) -> bool:
        """Read the live workspace declaration, avoiding duplicate registrations."""
        plugins = getattr(self._workspace, "plugins", None)
        registry = getattr(plugins, "slash_command_registry", None)
        match = registry.resolve(query) if registry is not None else None
        return bool(match and match[0].metadata.get("sdk_control") is True)

    def register_control_command(
        self,
        prefix: str,
        *,
        priority_level: int | None = None,
        owner: str | None = None,
    ) -> None:
        """Register a control command on this workspace's live registry."""
        self._command_registry.register_command(
            prefix,
            priority_level=10 if priority_level is None else priority_level,
            owner=owner,
        )

    def unregister_control_command(
        self,
        prefix: str,
        *,
        owner: str | None = None,
    ) -> bool:
        """Drop one command this *owner* previously registered here."""
        return self._command_registry.unregister_command(
            prefix,
            owner=owner,
        )

    def is_control_command(self, query: str) -> bool:
        """Whether *query* matches a command on this workspace."""
        return self._command_registry.is_control_command(query)

    @classmethod
    def from_env(
        cls,
        process: ProcessHandler,
        on_last_dispatch: OnLastDispatch = None,
        workspace_dir: Path | None = None,
    ) -> "ChannelManager":
        """
        Create channels from env and inject unified process
        (AgentRequest -> Event stream).
        process is typically workspace.stream_query.
        on_last_dispatch: called when a user send+reply was sent.
        """
        available = get_available_channels()
        registry = get_channel_registry()
        from ...config.channel_env import read_channel_env
        from ...config.utils import get_config_path
        from ...plugins.registry import PluginRegistry

        channels: list[BaseChannel] = [
            ch_cls.from_env(process, on_reply_sent=on_last_dispatch)
            for key, ch_cls in registry.items()
            if key in available
        ]
        workspace_dir = workspace_dir or get_config_path().parent
        env_channels = {}
        for key, row in PluginRegistry().get_channel_catalog().items():
            if key not in available or row.description_record is None:
                continue
            props = row.description_record.descriptor.config_schema.get(
                "properties",
                {},
            )
            values = {
                name: field["default"]
                for name, field in props.items()
                if "default" in field
            }
            values.update(read_channel_env(key, os.environ) or {})
            env_channels[key] = values
        env_config = SimpleNamespace(channels=env_channels)
        manager = cls(channels)
        manager._workspace_dir = workspace_dir
        manager._workspace_config = env_config
        try:
            for key in env_channels:
                if not channel_enabled(env_channels[key]):
                    continue
                context = _ChannelStartContext.capture(
                    manager,
                    key,
                    env_config,
                    "env",
                )
                context.prepared = context.prepare()
                channels.append(
                    instantiate_channel(
                        key,
                        env_config,
                        process=process,
                        on_last_dispatch=on_last_dispatch,
                        workspace_dir=workspace_dir,
                        config_source="env",
                        context=context,
                        manager=manager,
                    ),
                )
        except BaseException:
            for channel in tuple(manager._start_contexts):
                manager._release_unstarted(channel)
            raise
        for channel in channels:
            manager._attach_runtime(channel)
        manager._process = process
        manager._on_last_dispatch = on_last_dispatch
        return manager

    @classmethod
    def from_config(
        cls,
        process: ProcessHandler,
        config: "Config",
        on_last_dispatch: OnLastDispatch = None,
        workspace_dir: Path | None = None,
        *,
        defer_process_channels: bool = False,
    ) -> "ChannelManager":
        """Create channels from config (config.json or agent.json).

        Args:
            process: Process handler for agent communication
            config: Configuration object with channels
            on_last_dispatch: Callback for dispatch events
            workspace_dir: Agent workspace directory for channel state files
            defer_process_channels: Let the plugin projector construct process
                channels after their dependency admission.
        """
        if type(defer_process_channels) is not bool:
            raise ValueError("Invalid deferred process channel policy")
        available = get_available_channels()
        channels: list[BaseChannel] = []
        from .registry import selected_process_channels

        process_channels = selected_process_channels()
        manager = cls(channels)
        manager._workspace_dir = workspace_dir
        manager._workspace_config = config
        manager._applied_channel_configs = canonicalize_channels_map(config)
        manager._agent_language = getattr(config, "language", None) or "zh"
        for key in dict.fromkeys((*get_channel_registry(), *process_channels)):
            if defer_process_channels and key in process_channels:
                continue
            if key not in available:
                continue
            ch_cfg = channel_cfg_for_key(config, key)
            if ch_cfg is None or not channel_enabled(ch_cfg):
                continue
            try:
                context = None
                if key in process_channels:
                    context = _ChannelStartContext.capture(
                        manager,
                        key,
                        config,
                    )
                    context.prepared = context.prepare()
                channels.append(
                    instantiate_channel(
                        key,
                        config,
                        process=process,
                        on_last_dispatch=on_last_dispatch,
                        workspace_dir=workspace_dir,
                        context=context,
                        manager=manager,
                    ),
                )
            except Exception as e:
                logger.warning(
                    f"Failed to initialize channel {key}; "
                    f"skipping ({type(e).__name__})",
                )
                continue

        for channel in channels:
            manager._attach_runtime(channel)
        manager._process = process
        manager._on_last_dispatch = on_last_dispatch
        return manager

    def _bind_enqueue(self, channel):
        if (
            channel.channel in self._failed_channels
            or channel.channel in self._prepared_stop_channels
        ):
            return
        self._paused_channels.discard(channel.channel)
        if not getattr(channel, "uses_manager_queue", True):
            return
        if isinstance(channel, IsolatedChannelProxy):

            async def admit(payload):
                return await self.enqueue_async(
                    channel,
                    payload,
                    timeout=getattr(channel, "_admission_timeout", 30.0),
                )

            channel.set_enqueue_async(admit)
            channel._ingress_open = True
            channel._admission_wakeup = (
                self._queue_manager.wake_admissions
                if self._queue_manager is not None
                else None
            )
        else:
            channel.set_enqueue(
                self._make_enqueue_cb(channel.channel, channel),
            )

    def _close_ingress(self, channel):
        self._paused_channels.add(channel.channel)
        channel.set_enqueue(None)
        if isinstance(channel, IsolatedChannelProxy):
            channel.set_enqueue_async(None)
        if self._queue_manager is not None:
            self._queue_manager.wake_admissions()

    def _release_unstarted(self, channel):
        self._close_ingress(channel)
        if (
            isinstance(channel, IsolatedChannelProxy)
            and channel._owner_registry is not None
        ):
            from ...plugins.ownership import RuntimeStopReceipt

            evidence = RuntimeStopReceipt(True, "never started")
            release_wechat_auth(
                channel._owner_registry,
                getattr(channel, "_wechat_auth_claims", ()),
                evidence,
            )
            channel._wechat_auth_claims = ()
            channel._owner_registry.runtime_owners.release(
                channel._runtime_lease,
                evidence,
            )
        self._start_contexts.pop(channel, None)

    async def enqueue_async(
        self,
        channel: BaseChannel,
        payload: Any,
        *,
        timeout: float = 30.0,
    ) -> EnqueueResult:
        queue_manager = self._queue_manager
        if queue_manager is None:
            return EnqueueResult(False, "QUEUE_UNAVAILABLE", True)
        identity = channel._identity()

        def guard():
            current = self._find_channel(channel.channel)
            if (
                current is not None and current is not channel
            ) or channel._identity() != identity:
                return EnqueueResult(False, "STALE_GENERATION", False)
            if current is None or not channel._ingress_open:
                return EnqueueResult(False, "CHANNEL_STOPPING", True)
            return None

        priority = channel.input_priority(payload, self._command_registry)
        owned = OwnedQueuePayload(
            channel,
            identity.instance_id,
            identity.generation,
            payload,
        )
        try:
            item = IngressItem.reserve(payload, priority < 20)
        except (OverflowError, ValueError) as exc:
            return EnqueueResult(
                False,
                str(exc),
                isinstance(exc, OverflowError),
            )
        item.payload = owned
        result = None
        try:
            result = await queue_manager.admit(
                channel.channel,
                self._extract_session_id(channel, payload),
                priority,
                item,
                timeout=timeout,
                admission_guard=guard,
            )
            return result
        finally:
            if result is None or not result.accepted:
                item.charge.release()

    def _make_enqueue_cb(
        self,
        channel_id: str,
        owner=None,
    ) -> Callable[[Any], None]:
        """Bound SDK callbacks before scheduling work on the event loop."""

        def cb(payload: Any) -> None:
            loop = self._loop
            channel = owner or self._find_channel(channel_id)
            if loop is None or channel is None:
                return
            priority = channel.input_priority(payload, self._command_registry)
            item = (
                IngressItem.reserve(payload, priority < 20)
                if channel_id != "console"
                else payload
            )
            try:
                loop.call_soon_threadsafe(
                    self._enqueue_one,
                    channel,
                    priority,
                    item,
                )
            except BaseException:
                if isinstance(item, IngressItem):
                    item.charge.release()
                raise

        return cb

    def _extract_session_id(
        self,
        ch: BaseChannel,
        payload: Any,
    ) -> str:
        """Extract normalized session_id from payload.

        Args:
            ch: Channel instance
            payload: Native dict or AgentRequest

        Returns:
            Normalized session_id (e.g. "console:user1")

        Note:
            Uses same logic as ch.get_debounce_key for consistency
        """
        # Check if payload already has normalized session_id
        # (e.g. from batch merge or previous processing)
        if isinstance(payload, dict):
            existing_sid = payload.get("session_id")
            if existing_sid:
                return existing_sid

        if hasattr(payload, "session_id"):
            existing_sid = payload.session_id
            if existing_sid:
                return existing_sid

        # Use channel's debounce key (delegates to resolve_session_id)
        return ch.get_debounce_key(payload)

    def _enqueue_one(self, channel, priority, item):
        """Transfer a producer's input to the queue or release it on rejection."""
        channel_id = channel.channel
        manager = self._queue_manager

        def release():
            if isinstance(item, IngressItem):
                item.charge.release()

        if (
            manager is None
            or self._stopping
            or channel_id in self._paused_channels
            or self._find_channel(channel_id) is not channel
        ):
            release()
            return

        async def admit():
            payload = item.payload if isinstance(item, IngressItem) else item
            return await manager.admit(
                channel_id,
                self._extract_session_id(channel, payload),
                priority,
                item,
            )

        task = asyncio.create_task(admit())
        bucket = self._enqueue_tasks_by_channel.setdefault(channel_id, set())
        bucket.add(task)

        def finished(done):
            bucket.discard(done)
            if not bucket:
                self._enqueue_tasks_by_channel.pop(channel_id, None)
            if done.cancelled():
                release()
            elif done.exception() or not done.result().accepted:
                release()
                logger.warning(
                    "Channel input not admitted: %s (%s)",
                    channel_id,
                    type(done.exception()).__name__
                    if done.exception()
                    else done.result().reason_code,
                )

        task.add_done_callback(finished)

    def enqueue(self, channel_id: str, payload: Any) -> None:
        """Submit from a synchronous channel thread."""
        self._make_enqueue_cb(channel_id)(payload)

    async def _consume_queue(
        self,
        queue: asyncio.Queue,
        channel_id: str,
        session_id: str,
        priority_level: int,
    ) -> None:
        """Consumer function for UnifiedQueueManager.

        This implements the per-queue consumer loop with batch merging.

        Args:
            queue: The queue to consume from
            channel_id: Channel identifier
            session_id: Normalized session ID
            priority_level: Priority level

        Note:
            Preserves original batch merging logic (drain + merge)
        """
        logger.info(
            f"Consumer started: channel={channel_id} "
            f"priority={priority_level}",
        )

        while True:
            batch = []
            session_queue = None
            try:
                first = await queue.get()
                batch.append(first)
                payload = (
                    first.payload if isinstance(first, IngressItem) else first
                )
                first = None
                if self._workspace is not None and channel_id != "console":
                    # Claim before channel lookup can yield to an admission.
                    session_queue = queue
                    session_queue.hold_batch(1)

                # Re-fetch channel each iteration so replace_channel()
                # swaps are picked up automatically.
                ch = (
                    payload.channel
                    if isinstance(payload, OwnedQueuePayload)
                    else await self.get_channel(channel_id)
                )
                if not ch:
                    # Channel may be temporarily absent during a
                    # replace_channel() swap.  Retry a few times before
                    # giving up so we don't silently drop the payload.
                    for _retry in range(3):
                        await asyncio.sleep(0.5)
                        ch = await self.get_channel(channel_id)
                        if ch:
                            break
                    if not ch:
                        logger.error(
                            "Consumer: channel not found after"
                            " retries: channel_id=%s",
                            channel_id,
                        )
                        return

                # Drain queue for same-key payloads (batch merge logic)
                # Note: In new architecture, same-key means same QueueKey,
                # so all payloads in this queue already have same
                # (channel_id, session_id, priority_level).
                # We still drain to merge rapid-fire messages (e.g. images)
                while True:
                    try:
                        batch.append(queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break

                # Process batch (with merge logic). A shared-session
                # group chat can put several senders in one queue key, so
                # never merge across ACL identities.
                if session_queue is not None:
                    session_queue.hold_batch(len(batch))
                processed = await _complete_queue_batch(
                    ch,
                    batch,
                    session_queue,
                )
                if processed is None:
                    logger.debug(
                        f"Cancelled queue batch: channel={channel_id} "
                        f"priority={priority_level} batch_size={len(batch)}",
                    )
                    continue

                # Update processed count
                if self._queue_manager is not None:
                    await self._queue_manager.increment_processed(
                        channel_id,
                        session_id,
                        priority_level,
                        count=processed,
                    )

                logger.debug(
                    f"Processed batch: channel={channel_id} "
                    f"priority={priority_level} processed={processed} "
                    f"batch_size={len(batch)}",
                )

            except asyncio.CancelledError:
                logger.debug(
                    f"Consumer cancelled: channel={channel_id} "
                    f"priority={priority_level}",
                )
                raise
            except Exception as exc:
                logger.error(
                    f"Consumer failed: channel={channel_id} "
                    f"priority={priority_level} ({type(exc).__name__})",
                )
            finally:
                # Start custody at the first get, including channel lookup
                # and retries before batch execution can begin.
                if session_queue is not None:
                    session_queue.hold_batch(0)
                for item in batch:
                    queue.task_done()
                    if isinstance(item, IngressItem):
                        item.charge.release()
                item = None
                payload = None
                batch.clear()

    async def start_all(self) -> None:
        """Prepare queues and schedule each owned channel."""
        self._loop = asyncio.get_running_loop()
        if self._queue_manager is None:
            self._queue_manager = UnifiedQueueManager(
                consumer_fn=self._consume_queue,
                queue_maxsize=_CHANNEL_QUEUE_MAXSIZE,
            )
            self._queue_manager.start_cleanup_loop()
        self._stopping = False
        if self._defer_channel_start:
            return
        logger.debug(f"Checking startup tasks: channels={len(self.channels)}")
        for channel in list(self.channels):
            handle = self._channel_handle(channel)
            target = self._channel_targets.get(channel.channel)
            if id(channel) in self._started_channels or (
                target is not None and target.handle is handle
            ):
                continue
            generation = (
                channel._identity().generation
                if isinstance(channel, IsolatedChannelProxy)
                else None
            )
            target = _ChannelTargetState(
                key=channel.channel,
                status=f"pending",
                stage=f"registered",
                handle=handle,
                generation=generation,
                started_at=self._loop.time(),
                cold_start=True,
            )
            self._channel_targets[channel.channel] = target
            self._spawn_channel_start_task(target, bind_existing=True)

    def _reserve_channel_auth(self, channel):
        """Acquire claims before publishing or starting an isolated proxy."""
        if not isinstance(channel, IsolatedChannelProxy):
            return
        context = self._start_contexts.get(channel)
        if context is None:
            raise RuntimeError("CHANNEL_PREPARATION_STALE")
        context.bind(self)
        context.validate(self, channel)
        if context.row.plugin_id != "wechat" or context.key != "wechat":
            return
        channel._wechat_auth_claims = reserve_wechat_auth(
            channel._owner_registry,
            owner=context.owner,
            config=context.execution.config,
        )

    def _record_target_failure(
        self,
        key: str,
        exc: BaseException,
        *,
        stage: str,
        status: str = f"failed",
        handle: ChannelHandle | None = None,
        generation: int | None = None,
    ) -> None:
        """Persist non-empty target diagnostics even when no proxy exists."""
        detail = str(exc) or type(exc).__name__
        reason_code = getattr(exc, f"reason_code", None) or type(exc).__name__
        failure_stage = getattr(exc, f"stage", None) or stage
        self._channel_targets[key] = _ChannelTargetState(
            key=key,
            status=status,
            stage=failure_stage,
            handle=handle,
            error=detail,
            reason_code=str(reason_code),
            failure_stage=str(failure_stage),
            generation=generation,
        )

    def get_channel_target_status(self, key: str) -> dict[str, Any] | None:
        """Return workspace target state, including pre-proxy failures."""
        target = self._channel_targets.get(key)
        if target is None:
            return None
        return target.to_dict()

    def schedule_registered_start(
        self,
        key: str,
        handle: ChannelHandle,
    ) -> asyncio.Task[ChannelHandle] | None:
        """Schedule a cold-start target that was registered before commit."""
        target = self._channel_targets.get(key)
        if (
            self._stopping
            or target is None
            or target.handle is not handle
            or target.status != f"pending"
            or self._find_channel(key) is not handle.channel
        ):
            return None
        return self._spawn_channel_start_task(target)

    def _spawn_channel_start_task(
        self,
        target: _ChannelTargetState,
        *,
        bind_existing: bool = False,
    ) -> asyncio.Task[ChannelHandle]:
        """Track startup on the generation that owns the task."""
        resume = target.status == f"prepared"
        target.status = f"starting"
        target.stage = f"activate" if resume else f"launch"
        target.started_at = asyncio.get_running_loop().time()
        task = asyncio.create_task(
            self._run_channel_start_task(
                target,
                bind_existing=bind_existing,
                resume=resume,
            ),
        )
        target.task = task

        def finished(done):
            if target.task is done:
                target.task = None
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
        return task

    async def _start_owned(self, target: _ChannelTargetState) -> None:
        """Execute probe and local preparation (or legacy start) off-lock."""
        assert target.handle is not None
        channel = target.handle.channel
        key = target.key
        cold_start = target.cold_start
        if isinstance(channel, IsolatedChannelProxy):
            row = getattr(channel, f"_registration", None)
            ensure_probed = (
                getattr(row, f"ensure_probed", None)
                if row is not None
                else None
            )
            if callable(ensure_probed):
                target.stage = f"probe"
                await ensure_probed()
            if (
                self._stopping
                or key in self._prepared_stop_channels
                or self._find_channel(key) is not channel
            ):
                raise RuntimeError(f"CHANNEL_STOPPING")
            context = self._start_contexts.get(channel)
            if context is not None:
                context.validate(self, channel)
            target.stage = f"prepare"
            remaining = None
            if target.deadline is not None:
                remaining = target.deadline - asyncio.get_running_loop().time()
            await channel.start_prepare(
                cold_start=cold_start,
                prepare_timeout=remaining,
            )
            return

        target.stage = f"start"
        await channel.start()

    async def _run_channel_start_task(
        self,
        target: _ChannelTargetState,
        *,
        bind_existing: bool,
        resume: bool,
    ) -> ChannelHandle:
        """Probe and prepare outside the lock, then publish this generation."""
        handle = target.handle
        assert handle is not None
        key = target.key
        channel = handle.channel
        cold_start = target.cold_start

        def _still_current() -> bool:
            return (
                not self._stopping
                and self._channel_targets.get(key) is target
                and target.status == f"starting"
                and key not in self._prepared_stop_channels
                and self._find_channel(key) is channel
            )

        lock = self._channel_lifecycle_locks.setdefault(key, asyncio.Lock())
        try:
            if bind_existing:
                async with lock:
                    if (
                        not _still_current()
                        or id(channel) in self._started_channels
                    ):
                        return handle
                    self._bind_enqueue(channel)
                    self._reserve_channel_auth(channel)

            if not _still_current():
                raise RuntimeError(f"CHANNEL_STOPPING")

            if resume:
                self._verify_prepared_worker(channel)
            else:
                async with asyncio.timeout_at(target.deadline):
                    await self._start_owned(target)
                async with lock:
                    if not _still_current():
                        raise RuntimeError(f"CHANNEL_STOPPING")
                    context = self._start_contexts.get(channel)
                    if context is not None:
                        context.validate(self, channel)
                    if target.prepare_only:
                        target.status = f"prepared"
                        target.stage = f"driver_prepared"
                        return handle

            if (
                isinstance(channel, IsolatedChannelProxy)
                and channel._prepare_completed
            ):
                target.stage = f"activate"
                await channel.activate()

            async with lock:
                if not _still_current():
                    raise RuntimeError(f"CHANNEL_STOPPING")
                self._mark_running(key, handle)
            return handle
        except BaseException as exc:
            # When stop cancels us it owns the lock and cleanup.
            if target.status in {f"stopping", f"residual"}:
                raise
            stage = target.stage
            deliberate = isinstance(exc, asyncio.CancelledError) or (
                self._stopping
                or key in self._prepared_stop_channels
                or self._find_channel(key) is not channel
            )
            try:
                receipt = await self._discard_start(target)
            except BaseException as cleanup_exc:
                exc.binding = handle
                self._record_target_failure(
                    key,
                    exc,
                    stage=stage,
                    generation=target.generation,
                    status=f"residual",
                    handle=handle,
                )
                if not cold_start:
                    raise exc from cleanup_exc
                logger.error(
                    f"Background start cleanup failed for channel '{key}': "
                    f"{cleanup_exc}",
                )
                return handle
            if receipt is not None and not receipt.stopped:
                exc.binding = handle
                self._record_target_failure(
                    key,
                    exc,
                    stage=stage,
                    generation=target.generation,
                    status=f"residual",
                    handle=handle,
                )
            elif receipt is not None and not deliberate:
                self._record_target_failure(
                    key,
                    exc,
                    stage=stage,
                    generation=target.generation,
                )
            if cold_start:
                if not deliberate:
                    detail = str(exc) or type(exc).__name__
                    logger.error(
                        f"Background channel startup failed: "
                        f"channel={key} stage={stage} error={detail}",
                    )
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return handle
            raise

    def _mark_running(self, key: str, handle: ChannelHandle) -> None:
        self._start_contexts.pop(handle.channel, None)
        self._started_channels.add(id(handle.channel))
        self._failed_channels.discard(key)
        target = self._channel_targets[key]
        target.status = target.stage = f"running"
        if target.config_snapshot is not None:
            self._applied_channel_configs[key] = target.config_snapshot

    def _prepared_target(self, key: str, handle: ChannelHandle):
        target = self._channel_targets.get(key)
        if (
            self._stopping
            or target is None
            or target.handle is not handle
            or target.status != f"prepared"
            or self._find_channel(key) is not handle.channel
        ):
            raise RuntimeError(f"CHANNEL_PREPARATION_STALE")
        return target

    def verify_prepared_channel(self, key: str, handle: ChannelHandle) -> None:
        """Re-check a prepared candidate right before business commit."""
        self._prepared_target(key, handle)
        self._verify_prepared_worker(handle.channel)

    def _verify_prepared_worker(self, channel):
        context = self._start_contexts.get(channel)
        if context is not None:
            context.validate(self, channel)
        if isinstance(channel, IsolatedChannelProxy):
            health = channel.channel_process.health_snapshot()
            if (
                health[f"state"] != f"ready"
                or channel.channel_process.exited_before_stop
            ):
                raise RuntimeError(
                    health.get(f"last_error") or f"WORKER_EXITED",
                )
            if (
                channel.supports_prepare
                and health.get(f"prepare_state") != f"prepared"
            ):
                raise RuntimeError(f"DRIVER_NOT_PREPARED")

    async def activate_prepared_channel(
        self,
        key: str,
        handle: ChannelHandle,
    ) -> None:
        """Resume startup under the same ownership and stop rules."""
        async with self._channel_lifecycle_locks[key]:
            target = self._prepared_target(key, handle)
            task = self._spawn_channel_start_task(target)
        await self._start_registered(target, activation=task)

    def _log_drain_timeout(self, key, stage, pending=None):
        channel = self._find_channel(key)
        spec = getattr(channel, "_launch_spec", None)
        health = (
            channel.channel_process.health_snapshot()
            if isinstance(channel, IsolatedChannelProxy)
            else {}
        )
        logger.warning(
            "Channel drain timeout: channel=%s stage=%s pending=%s "
            "instance=%s generation=%s worker_state=%s platform_state=%s",
            key,
            stage,
            pending,
            getattr(spec, "instance_id", None),
            getattr(spec, "generation", None),
            health.get("state"),
            health.get("platform_state"),
        )

    def _channel_enqueue_tasks(self, key: str) -> set[asyncio.Task]:
        return {
            task
            for task in self._enqueue_tasks_by_channel.get(key, ())
            if not task.done()
        }

    @staticmethod
    def _channel_debounce_tasks(
        channel: BaseChannel | None,
    ) -> set[asyncio.Task]:
        if channel is None:
            return set()
        timers = getattr(channel, "_debounce_timers", None)
        if not isinstance(timers, dict):
            return set()
        return {task for task in timers.values() if not task.done()}

    async def _drain_channel(self, key, timeout, *, channel_handoff=False):
        deadline = asyncio.get_running_loop().time() + timeout
        enqueue_tasks = self._channel_enqueue_tasks(key)
        if enqueue_tasks:
            _, pending = await asyncio.wait(
                list(enqueue_tasks),
                timeout=max(0.0, deadline - asyncio.get_running_loop().time()),
            )
            if pending:
                self._log_drain_timeout(key, "enqueue", len(pending))
                return False
        debounce_tasks = self._channel_debounce_tasks(self._find_channel(key))
        if debounce_tasks:
            _, pending = await asyncio.wait(
                list(debounce_tasks),
                timeout=max(0.0, deadline - asyncio.get_running_loop().time()),
            )
            if pending:
                self._log_drain_timeout(key, "debounce", len(pending))
                return False
        if (
            self._queue_manager is not None
            and not await self._queue_manager.drain(
                key,
                timeout=max(0, deadline - asyncio.get_running_loop().time()),
            )
        ):
            self._log_drain_timeout(key, "queue")
            return False
        sessions = getattr(self._workspace, "sessions", None)
        if sessions is not None:
            tasks = await sessions.snapshot_active_tasks(
                owner=self._workspace,
                channel_id=key,
                channel_handoff=channel_handoff,
                drain=True,
            )
            completed = await sessions.wait_tasks_done(
                list(tasks.values()),
                timeout=max(0, deadline - asyncio.get_running_loop().time()),
            )
            if not completed:
                self._log_drain_timeout(
                    key,
                    "sessions",
                    sum(not task.done() for task in tasks.values()),
                )
            return completed
        return True

    def resume_ingress(self):
        """Resume retained owners after a rejected drain."""
        self._stopping = False
        for channel in self.channels:
            if channel.channel not in self._failed_channels:
                self._bind_enqueue(channel)

    def _retain_stop_failure(self, channel, detail: str) -> StopReceipt:
        """Keep ownership and report incomplete cleanup until a retry."""
        key = channel.channel
        self._failed_channels.add(key)
        target = self._channel_targets.get(key)
        if target is not None and target.handle is self._channel_handle(
            channel,
        ):
            target.status = f"residual"
            target.stage = target.failure_stage = f"stop"
            target.reason_code = f"CHANNEL_STOP_INCOMPLETE"
            target.error = detail
        return self._stop_receipt(channel, False, detail)

    async def _prepare_channel_stop(self, channel):
        """Retain owners whose preparation failed or cannot be resumed."""
        key = channel.channel
        if self._find_channel(key) is not channel:
            return None
        try:
            # Legacy duck-typed channels may not implement the optional hook.
            prepare = getattr(channel, "prepare_stop", None)
            if (
                prepare is not None
                and await prepare()
                and self._find_channel(key) is channel
            ):
                self._prepared_stop_channels.add(key)
        except asyncio.CancelledError:
            if self._find_channel(key) is channel:
                self._retain_stop_failure(channel, f"CHANNEL_STOP_CANCELLED")
            raise
        except Exception as exc:  # noqa: BLE001
            if self._find_channel(key) is not channel:
                return None
            logger.exception("Failed to prepare channel '%s'", key)
            return self._retain_stop_failure(
                channel,
                str(exc) or type(exc).__name__,
            )
        return None

    async def quiesce(
        self,
        *,
        timeout=None,
        for_stop=False,
        channel_handoff=False,
    ) -> bool:
        """Close admission, drain, and optionally prepare owners to stop.

        ``channel_handoff`` requires the agent's delivery lock throughout
        channel replacement; ordinary shutdown must keep its default.
        """
        deadline = asyncio.get_running_loop().time() + (
            _CHANNEL_DRAIN_TIMEOUT if timeout is None else timeout
        )
        for channel in self.channels:
            self._close_ingress(channel)
        try:
            if for_stop:
                from ...plugins.lifecycle import QuiescenceError

                self._stopping = True
                for channel in list(self.channels):
                    receipt = await self._prepare_channel_stop(channel)
                    if receipt is not None:
                        raise QuiescenceError(receipt.detail, receipt=receipt)
            if self._enqueue_tasks:
                _, pending = await asyncio.wait(
                    list(self._enqueue_tasks),
                    timeout=max(
                        0,
                        deadline - asyncio.get_running_loop().time(),
                    ),
                )
                if pending:
                    self._log_drain_timeout("*", "enqueue", len(pending))
                    self.resume_ingress()
                    return False
            for channel in list(self.channels):
                if not await self._drain_channel(
                    channel.channel,
                    max(0, deadline - asyncio.get_running_loop().time()),
                    channel_handoff=channel_handoff,
                ):
                    self.resume_ingress()
                    return False
        except BaseException:
            self.resume_ingress()
            raise
        return True

    async def stop_all(self, *, channel_handoff=False) -> None:
        """Stop consumers only after all admitted work and owners quiesce."""
        from ...plugins.lifecycle import QuiescenceError

        self._stopping = True
        await self.cancel_pending_config_applies()
        if not await self.quiesce(
            for_stop=True,
            channel_handoff=channel_handoff,
        ):
            raise QuiescenceError("CHANNEL_DRAIN_TIMEOUT")
        receipts = await asyncio.gather(
            *(
                self.stop_one(ch.channel, channel_handoff=channel_handoff)
                for ch in list(self.channels)
            ),
            return_exceptions=True,
        )
        for result in receipts:
            if isinstance(result, BaseException):
                raise result
        failures = [
            r
            for r in receipts
            if isinstance(r, StopReceipt)
            and not r.stopped
            and r.detail != "not running"
        ]
        if failures:
            logger.warning(f"Channel cleanup failed: count={len(failures)}")
            raise QuiescenceError(
                "Channel cleanup incomplete",
                receipt=failures[0],
            )
        if self._queue_manager is not None:
            await self._queue_manager.stop_all()
            self._queue_manager = None
        self._stopping = True
        logger.info(f"Channel manager stopped")

    def _find_channel(self, key: str) -> BaseChannel | None:
        return next((c for c in self.channels if c.channel == key), None)

    async def start_one(
        self,
        key: str,
        workspace_config: Any,
        *,
        expected_registration=None,
        cold_start: bool = False,
        batch: ChannelStartupBatch | None = None,
        replace_from=None,
    ) -> ChannelHandle:
        """Register one target and start it outside the lifecycle lock."""
        from ...plugins.lifecycle import REGISTER_WALL_CLOCK_SECONDS
        from ...plugins.registry import PluginRegistry
        from ...utils.io_utils import run_sync_io
        from .registry import selected_process_channels

        registry = PluginRegistry()
        lock = self._channel_lifecycle_locks.setdefault(key, asyncio.Lock())
        effective_config = workspace_config or self._workspace_config

        defer_schedule = batch is not None and batch.background
        prepare_only = batch is not None and not batch.background
        cold_start = defer_schedule or (batch is None and cold_start)
        deadline = batch.deadline if batch else None
        if not cold_start and deadline is None:
            deadline = (
                asyncio.get_running_loop().time() + REGISTER_WALL_CLOCK_SECONDS
            )

        def current_owner():
            if self._stopping or self._defer_channel_start:
                raise RuntimeError("CHANNEL_STOPPING")
            row = registry.get_channel_registration(key)
            if expected_registration is not None and row is not (
                expected_registration
            ):
                raise RuntimeError("stale channel registration")
            if not registry.projector.start_allowed(
                "channel",
                key,
                row.plugin_id if row is not None else key,
                self._workspace,
                batch=batch,
            ):
                raise RuntimeError("CHANNEL_STOPPING")
            existing = self._find_channel(key)
            if existing is None:
                return row, None
            if (
                key in selected_process_channels()
                and getattr(existing, f"_registration", None) is not row
            ):
                raise RuntimeError("CHANNEL_ALREADY_OWNED")
            if (
                key in self._failed_channels
                or key in self._prepared_stop_channels
            ):
                error = RuntimeError(f"Channel '{key}' has not stopped")
                error.binding = self._channel_handle(existing)
                raise error
            return row, self._channel_handle(existing)

        async def join(handle: ChannelHandle) -> ChannelHandle:
            target = self._channel_targets.get(key)
            if (
                cold_start
                or not isinstance(handle.channel, IsolatedChannelProxy)
                or target is None
                or target.handle is not handle
            ):
                return handle
            if target.task is not None:
                async with asyncio.timeout_at(deadline):
                    try:
                        await asyncio.shield(target.task)
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            raise
            # A retained handle can belong to a failed stop. Only its owner
            # may release an uncommitted pending or prepared target.
            current = self._channel_targets.get(key)
            if (
                current is target
                and target.status == f"running"
                and self._find_channel(key) is handle.channel
            ):
                return handle
            error = RuntimeError(
                (current.error if current else None)
                or f"Channel '{key}' is not running",
            )
            if (
                current
                and current.handle is handle
                and current.status == f"residual"
            ):
                error.binding = handle
            raise error

        async with lock:
            row, existing = current_owner()
        if existing is not None:
            return await join(existing)

        process = self._process
        if process is None and self._workspace is not None:
            process = getattr(self._workspace, "stream_query", None)
        if process is None:
            exc = RuntimeError(
                f"Cannot start channel '{key}': no process handler",
            )
            self._record_target_failure(key, exc, stage=f"register")
            raise exc
        workspace_dir = self._workspace_dir
        if workspace_dir is None and self._workspace is not None:
            workspace_dir = getattr(self._workspace, "workspace_dir", None)
        context = None
        if key in selected_process_channels():
            try:
                context = _ChannelStartContext.capture(
                    self,
                    key,
                    effective_config,
                    batch=batch,
                )
                context.bind(self)
                context.prepared = await run_sync_io(context.prepare)
            except Exception as error:
                # A sibling may already own the target after config I/O.
                if self._find_channel(key) is None:
                    self._record_target_failure(key, error, stage=f"config")
                raise

        async def register(row) -> _ChannelTargetState:
            registered = False
            channel = None
            started_cfg = channel_cfg_for_key(effective_config, key)
            cfg_snapshot = (
                canonicalize_channel_config(started_cfg)
                if started_cfg is not None
                else None
            )
            try:
                if context is not None:
                    context.validate(self)
                channel = instantiate_channel(
                    key,
                    effective_config,
                    process=process,
                    on_last_dispatch=self._on_last_dispatch,
                    workspace_dir=workspace_dir,
                    context=context,
                    manager=self,
                )
                channel._language = self._resolve_agent_language(
                    effective_config,
                )
                self._reserve_channel_auth(channel)
                self._attach_runtime(channel)
                if self._workspace is not None:
                    channel.set_workspace(
                        self._workspace,
                        self._command_registry,
                    )
                self._bind_enqueue(channel)
                async with self._lock:
                    if context is not None:
                        context.validate(self, channel)
                    self.channels.append(channel)
                    registered = True
                    self._sync_projector_binding(key, replace_from, channel)
                handle = self._channel_handle(channel)
                generation = (
                    channel._identity().generation
                    if isinstance(channel, IsolatedChannelProxy)
                    else None
                )
                target = _ChannelTargetState(
                    key=key,
                    status=f"pending",
                    stage=f"registered",
                    handle=handle,
                    generation=generation,
                    started_at=asyncio.get_running_loop().time(),
                    cold_start=cold_start,
                    deadline=deadline,
                    prepare_only=prepare_only,
                    config_snapshot=cfg_snapshot,
                )
                self._channel_targets[key] = target
                return target
            except BaseException as exc:
                if channel is not None and not registered:
                    self._release_unstarted(channel)
                if not isinstance(exc, asyncio.CancelledError):
                    self._record_target_failure(
                        key,
                        exc,
                        stage=f"construct",
                    )
                raise

        # A sibling may have published the target during config I/O.
        async with lock:
            row, existing = current_owner()
            if existing is None:
                target = await register(row)
                if cold_start and not defer_schedule:
                    self._spawn_channel_start_task(target)
        if existing is not None:
            return await join(existing)
        if not cold_start:
            await self._start_registered(target)
        assert target.handle is not None
        if batch is not None:
            batch.prepared.append((self, key, target.handle))
        return target.handle

    async def _start_registered(
        self,
        target: _ChannelTargetState,
        *,
        activation: asyncio.Task[ChannelHandle] | None = None,
    ) -> ChannelHandle:
        """Own cleanup even when cancelled before the task's first step."""
        task = activation or self._spawn_channel_start_task(target)
        try:
            return await task
        except asyncio.CancelledError:
            if target.status == f"starting":
                await self._discard_start(target)
            elif (
                activation is not None
                and target.status in {f"stopping", f"residual"}
                and not asyncio.current_task().cancelling()
            ):
                # A local stop must not cancel other workspaces' release.
                raise RuntimeError(f"CHANNEL_STOPPING") from None
            raise

    async def _discard_start(self, target: _ChannelTargetState):
        """Retire only this generation without cancelling its caller."""
        from ...utils.io_utils import run_async_to_completion

        key = target.key
        handle = target.handle
        assert handle is not None
        target.task = None
        async with self._channel_lifecycle_locks[key]:
            if (
                self._channel_targets.get(key) is not target
                or target.status in {f"stopping", f"residual"}
                or self._find_channel(key) is not handle.channel
            ):
                return None
            receipt = await run_async_to_completion(
                self._stop_one_unlocked(key, expected_channel=handle.channel),
            )
            if receipt.stopped:
                self._sync_projector_binding(key, handle.channel, None)
            return receipt

    async def stop_one(
        self,
        key: str,
        *,
        expected: ChannelHandle | None = None,
        channel_handoff: bool = False,
        retire_reaped: bool = False,
    ) -> StopReceipt:
        """Stop one channel, retaining its handle until stop succeeds."""
        channel = self._find_channel(key)
        if channel is not None and (
            expected is None or expected.channel is channel
        ):
            apply_task = self._config_apply_tasks.get(key)
            if (
                apply_task is not None
                and apply_task is not asyncio.current_task()
                and not apply_task.done()
            ):
                self._config_apply_tasks.pop(key, None)
                self._config_apply_targets.pop(key, None)
                apply_task.cancel()
                await asyncio.gather(apply_task, return_exceptions=True)
            self._close_ingress(channel)
        lock = self._channel_lifecycle_locks.setdefault(key, asyncio.Lock())
        async with lock:
            if channel is not None and self._find_channel(key) is None:
                return self._stop_receipt(channel, True)
            if expected is not None and (
                expected.key != key
                or expected.channel is not self._find_channel(key)
            ):
                return StopReceipt(
                    key=key,
                    stopped=True,
                    detail="stale binding",
                )
            from ...utils.io_utils import run_async_to_completion

            receipt = await run_async_to_completion(
                self._stop_one_unlocked(key, channel_handoff=channel_handoff),
            )
            if retire_reaped and not receipt.stopped:
                if await self._retire_reaped_channel(channel, receipt):
                    receipt.recovered_crash = (
                        channel.channel_process.exited_before_stop
                    )
            return receipt

    async def _stop_one_unlocked(
        self,
        key: str,
        *,
        channel_handoff: bool = False,
        allow_rebind: bool = True,
        expected_channel: BaseChannel | None = None,
    ) -> StopReceipt:
        async with self._lock:
            channel = self._find_channel(key)
        if channel is None:
            return StopReceipt(key=key, stopped=False, detail="not running")
        if expected_channel is not None and channel is not expected_channel:
            return StopReceipt(key=key, stopped=True, detail=f"stale binding")
        target = self._channel_targets.get(key)
        if target is not None and target.handle is self._channel_handle(
            channel,
        ):
            allow_rebind = allow_rebind and target.status == f"running"
            target.status = f"stopping"
            task = target.task
            if task is not None and not task.done():
                task.cancel()
                _, pending = await asyncio.wait(
                    {task},
                    timeout=_CHANNEL_START_STOP_TIMEOUT,
                )
                if pending:
                    return self._retain_stop_failure(
                        channel,
                        f"channel startup is still pending",
                    )
        self._close_ingress(channel)
        receipt = await self._prepare_channel_stop(channel)
        if receipt is not None:
            return receipt
        if not await self._drain_channel(
            key,
            _CHANNEL_DRAIN_TIMEOUT,
            channel_handoff=channel_handoff,
        ):
            if (
                allow_rebind
                and not self._stopping
                and key not in self._prepared_stop_channels
            ):
                self._bind_enqueue(channel)
                if target is not None:
                    target.status = f"running"
                return self._stop_receipt(
                    channel,
                    False,
                    f"CHANNEL_DRAIN_TIMEOUT",
                )
            return self._retain_stop_failure(channel, f"CHANNEL_DRAIN_TIMEOUT")
        if isinstance(channel, IsolatedChannelProxy):
            channel.last_stop_result = None
        try:
            await channel.stop()
        except asyncio.CancelledError:
            self._retain_stop_failure(channel, f"CHANNEL_STOP_CANCELLED")
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(
                f"Failed to stop channel {key} ({type(exc).__name__})",
            )
            return self._retain_stop_failure(
                channel,
                str(exc) or type(exc).__name__,
            )
        receipt = self._stop_receipt(channel, True)
        evidence = runtime_stop_receipt(receipt, self._channel_handle(channel))
        if not evidence.stopped:
            return self._retain_stop_failure(
                channel,
                receipt.detail or f"CHANNEL_STOP_INCOMPLETE",
            )
        async with self._lock:
            self._forget_channel(channel)
        if (
            isinstance(channel, IsolatedChannelProxy)
            and getattr(channel, "_runtime_lease", None) is not None
        ):
            release_wechat_auth(
                channel._owner_registry,
                getattr(channel, "_wechat_auth_claims", ()),
                evidence,
            )
            channel._wechat_auth_claims = ()
            channel._owner_registry.runtime_owners.release(
                channel._runtime_lease,
                evidence,
            )
        return receipt

    def _forget_channel(self, channel):
        self.channels = [item for item in self.channels if item is not channel]
        self._failed_channels.discard(channel.channel)
        self._prepared_stop_channels.discard(channel.channel)
        self._started_channels.discard(id(channel))
        self._start_contexts.pop(channel, None)
        target = self._channel_targets.get(channel.channel)
        if target is not None and (
            target.handle is None or target.handle.channel is channel
        ):
            self._channel_targets.pop(channel.channel, None)

    async def _retire_reaped_channel(self, channel, receipt):
        if receipt.detail != "CHANNEL_STOP_INCOMPLETE" or not isinstance(
            channel,
            IsolatedChannelProxy,
        ):
            return False
        lease = getattr(channel, "_runtime_lease", None)
        result = channel.last_stop_result
        async with self._lock:
            if (
                lease is None
                or result is None
                or self._find_channel(receipt.key) is not channel
                or receipt.instance_id != lease.instance_id
                or receipt.generation != lease.generation
            ):
                return False
            owners = channel._owner_registry.runtime_owners
            if not owners.retire_reaped_channel(lease, channel, result):
                return False
            self._forget_channel(channel)
            channel._wechat_auth_claims = ()
        logger.warning(
            "Retired %s generation %s after exit %s without a stop reply",
            receipt.key,
            receipt.generation,
            result.returncode,
        )
        return True

    @staticmethod
    def _stop_receipt(channel, stopped, detail=""):
        spec = (
            channel._launch_spec
            if isinstance(channel, IsolatedChannelProxy)
            else None
        )
        result = channel.last_stop_result if spec is not None else None
        return StopReceipt(
            key=channel.channel,
            stopped=stopped,
            detail=detail,
            instance_id=spec.instance_id if spec else None,
            generation=channel._identity().generation if spec else None,
            **(
                {
                    name: getattr(result, name)
                    for name in (
                        "exited",
                        "returncode",
                        "forced",
                        "residual",
                    )
                }
                if result is not None
                else {}
            ),
        )

    async def get_channel(self, channel: str) -> Optional[BaseChannel]:
        async with self._lock:
            for ch in self.channels:
                if ch.channel == channel:
                    return ch
            return None

    async def get_channel_health(
        self,
        channel_name: str,
    ) -> Dict[str, Any]:
        """Get health status for a specific channel.

        Args:
            channel_name: Channel identifier (e.g. "dingtalk", "telegram")

        Returns:
            Health status dict from the channel's health_check() method or
            retained target state when startup is in progress or failed.

        Raises:
            KeyError: If channel is not found in this manager.
        """
        channel_instance = await self.get_channel(channel_name)
        target = self._channel_targets.get(channel_name)
        if channel_instance is None:
            if target is not None and target.status in {
                f"pending",
                f"starting",
                f"failed",
                f"residual",
            }:
                return {
                    f"channel": channel_name,
                    f"status": f"unhealthy",
                    f"state": target.status,
                    f"platform_state": f"disconnected",
                    **target.to_dict(),
                }
            raise KeyError(f"Channel not found: {channel_name}")
        try:
            health = await channel_instance.health_check()
            if target is not None:
                if target.status == f"residual":
                    health.update(target.to_dict(), status=f"unhealthy")
                else:
                    health.setdefault(f"worker_state", target.status)
                    health.setdefault(f"stage", target.stage)
            return health
        except Exception as exc:
            logger.error(
                f"Channel {channel_name} health check failed "
                f"({type(exc).__name__})",
            )
            return {
                "channel": channel_name,
                "status": "unhealthy",
                "detail": str(exc),
            }

    async def wait_for_channel_switch(self, key: str) -> None:
        """Await the active switch/rollback task without polling the lock."""
        current = asyncio.current_task()
        while True:
            tasks = {
                task
                for task in self._active_switch_tasks.get(key, ())
                if task is not current and not task.done()
            }
            apply_task = self._config_apply_tasks.get(key)
            pending = self._config_apply_targets.get(key)
            if (
                apply_task is not None
                and not apply_task.done()
                and apply_task is not current
                and pending is not None
                and pending.phase == f"switching"
            ):
                tasks.add(apply_task)
            if not tasks:
                return
            await asyncio.wait(tasks)

    def switching_channels(self) -> set[str]:
        """Return channels whose config-apply coordinator is switching."""
        return {
            key
            for key, target in self._config_apply_targets.items()
            if target.phase == "switching"
        }

    def active_switch_channels(self) -> set[str]:
        """Return all channels currently undergoing any switch or restart."""
        active = self.switching_channels()
        active.update(
            key
            for key, tasks in self._active_switch_tasks.items()
            if any(not task.done() for task in tasks)
        )
        return active

    def failed_channel_target(self, key: str, workspace_config: Any) -> bool:
        """Check whether the candidate would retry a failed channel target."""
        failed = self._failed_target_configs.get(key)
        return failed is not None and failed == canonicalize_channel_config(
            channel_cfg_for_key(workspace_config, key),
        )

    async def _settle_pending_config_apply_for_restart(
        self,
        channel_name: str,
    ) -> bool:
        """Share an active config-apply task with manual restart.

        Waits up to ``_CHANNEL_DRAIN_TIMEOUT`` while the shared task is in
        ``waiting_drain`` without cancelling it on timeout, then waits out
        ``switching`` under the channel lifecycle lock regardless of login
        duration. Returns ``True`` when a shared task completed.
        """
        from ...plugins.lifecycle import QuiescenceError

        drain_deadline = time.monotonic() + _CHANNEL_DRAIN_TIMEOUT
        waited_for_shared = False
        while True:
            existing_task = self._config_apply_tasks.get(channel_name)
            pending = self._config_apply_targets.get(channel_name)
            if existing_task is None or existing_task.done():
                return waited_for_shared
            waited_for_shared = True
            if pending is not None and pending.phase == "switching":
                await self.wait_for_channel_switch(channel_name)
                await asyncio.sleep(0)
                drain_deadline = time.monotonic() + _CHANNEL_DRAIN_TIMEOUT
                continue
            remaining = drain_deadline - time.monotonic()
            if remaining <= 0:
                channel = self._find_channel(channel_name)
                receipt = (
                    self._stop_receipt(channel, False, "CHANNEL_DRAIN_TIMEOUT")
                    if channel is not None
                    else StopReceipt(
                        key=channel_name,
                        stopped=False,
                        detail="CHANNEL_DRAIN_TIMEOUT",
                    )
                )
                raise QuiescenceError(
                    "CHANNEL_DRAIN_TIMEOUT",
                    receipt=receipt,
                )
            if pending is not None:
                pending.wake.set()
            await asyncio.sleep(min(0.05, remaining))

    async def restart_channel(self, channel_name: str) -> Dict[str, Any]:
        """Replace or rebuild the current channel generation cleanly."""
        from ...plugins.registry import PluginRegistry

        # Repair can already own the plugin lock. Check it in the caller,
        # before handing the restart to a separate task.
        registry = PluginRegistry()
        row = registry.get_channel_registration(channel_name)
        if row is not None:
            await registry.wait_plugin_lifecycle(row.plugin_id)

        existing_restart = self._active_restart_tasks.get(channel_name)
        if existing_restart is not None and not existing_restart.done():
            return await asyncio.shield(existing_restart)

        task = asyncio.create_task(self._restart_channel_owned(channel_name))
        self._active_restart_tasks[channel_name] = task

        def release(done):
            if self._active_restart_tasks.get(channel_name) is done:
                self._active_restart_tasks.pop(channel_name, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(release)
        return await asyncio.shield(task)

    async def _restart_channel_owned(
        self,
        channel_name: str,
    ) -> Dict[str, Any]:
        from ...config.config import load_agent_config
        from ...plugins.lifecycle import QuiescenceError
        from ...plugins.registry import PluginRegistry
        from ...utils.io_utils import run_sync_io

        registry = PluginRegistry()
        waited_for_switch = (
            await self._settle_pending_config_apply_for_restart(channel_name)
        )
        workspace = self._workspace
        if waited_for_switch and (
            workspace is not None or self._workspace_config is not None
        ):
            latest_cfg = (
                await run_sync_io(load_agent_config, workspace.agent_id)
                if workspace is not None
                else self._workspace_config
            )
            latest_target = canonicalize_channel_config(
                channel_cfg_for_key(latest_cfg, channel_name),
            )
            status = self._config_apply_statuses.get(channel_name)
            if (
                status is not None
                and status.state == "failed"
                and self._failed_target_configs.get(channel_name)
                == latest_target
            ):
                raise RuntimeError(
                    status.error or f"Channel '{channel_name}' reload failed",
                )
            if (
                status is not None
                and status.state == "applied"
                and status.mode != "hot_apply"
                and self._applied_channel_configs.get(channel_name)
                == latest_target
            ):
                if self._find_channel(channel_name) is None:
                    raise KeyError(f"Channel not found: {channel_name}")
                return {
                    "channel": channel_name,
                    "status": "restarted",
                    "detail": "Channel restarted",
                }
        self._failed_target_configs.pop(channel_name, None)
        if workspace is None and self._workspace_config is None:
            raise RuntimeError("Cannot restart channel: workspace not set")

        target_state = self._channel_targets.get(channel_name)
        if (
            channel_name in self._failed_channels
            or (
                target_state is not None and target_state.status == f"residual"
            )
        ) and self._find_channel(channel_name) is None:
            raise QuiescenceError(
                f"Channel '{channel_name}' has incomplete cleanup",
            )

        effective_cfg = (
            await run_sync_io(load_agent_config, workspace.agent_id)
            if workspace is not None
            else self._workspace_config
        )
        ch_cfg = channel_cfg_for_key(effective_cfg, channel_name)
        if self._find_channel(channel_name) is None:
            if ch_cfg is not None and not channel_enabled(ch_cfg):
                raise RuntimeError(f"Channel '{channel_name}' is disabled")
            row = registry.get_channel_registration(channel_name)
            builtin = get_channel_registry().get(channel_name)
            can_rebuild = (
                (
                    (row is not None and row.global_enabled)
                    or builtin is not None
                )
                and ch_cfg is not None
                and channel_enabled(ch_cfg)
            )
            if not can_rebuild:
                if row is not None and not row.global_enabled:
                    raise RuntimeError(
                        f"Channel '{channel_name}' is disabled",
                    )
                raise KeyError(f"Channel not found: {channel_name}")

        config_loader = (
            (lambda: load_agent_config(workspace.agent_id))
            if workspace is not None
            else None
        )
        logger.info(f"Restarting channel {channel_name}")
        await self.replace_channel(
            channel_name,
            effective_cfg,
            recover_reaped=True,
            config_loader=config_loader,
            mark_applied=True,
        )
        logger.info(f"Channel {channel_name} restarted")
        return {
            "channel": channel_name,
            "status": "restarted",
            "detail": "Channel restarted",
        }

    def set_workspace(self, workspace) -> None:
        """Set workspace and inject to all channels.

        Args:
            workspace: Workspace instance with sessions and chat_manager
        """
        self._workspace = workspace
        for ch in self.channels:
            ch.set_workspace(workspace, self._command_registry)
        logger.info(
            f"Injected workspace into {len(self.channels)} channels",
        )

    async def clear_queue(
        self,
        channel_id: str,
        session_id: str,
        priority_level: int,
    ) -> int:
        """Clear a specific queue.

        Args:
            channel_id: Channel identifier
            session_id: Session identifier
            priority_level: Priority level

        Returns:
            Number of messages cleared
        """
        if self._queue_manager is None:
            return 0
        return await self._queue_manager.clear_queue(
            channel_id,
            session_id,
            priority_level,
        )

    async def replace_channel(
        self,
        new_channel: BaseChannel | str,
        workspace_config=None,
        *,
        recover_reaped: bool = False,
        config_loader: Callable[[], Any] | None = None,
        mark_applied: bool = False,
    ) -> None:
        """Drain and stop the old owner before constructing its successor."""
        from ...plugins.lifecycle import QuiescenceError
        from ...utils.io_utils import run_async_to_completion, run_sync_io

        key = (
            new_channel
            if isinstance(new_channel, str)
            else new_channel.channel
        )
        if isinstance(new_channel, IsolatedChannelProxy):
            if self._find_channel(key) is new_channel:
                raise RuntimeError("CHANNEL_ALREADY_OWNED")
            context = self._start_contexts.get(new_channel)
            if context is None:
                raise RuntimeError("CHANNEL_PREPARATION_STALE")
            context.bind(self)
            context.validate(self, new_channel)

        async def _do_replace() -> Any:
            switch_lock = self._channel_switch_locks.setdefault(
                key,
                asyncio.Lock(),
            )
            lifecycle_lock = self._channel_lifecycle_locks.setdefault(
                key,
                asyncio.Lock(),
            )
            reconcile_local: Any = None
            async with switch_lock:
                if self._stopping:
                    raise RuntimeError("CHANNEL_STOPPING")
                async with lifecycle_lock:
                    old = self._find_channel(key)
                    config = (
                        await run_sync_io(config_loader)
                        if config_loader is not None
                        else (workspace_config or self._workspace_config)
                    )
                    if old is not None:
                        receipt = await run_async_to_completion(
                            self._stop_one_unlocked(key),
                        )
                        if not receipt.stopped and not (
                            recover_reaped
                            and await self._retire_reaped_channel(old, receipt)
                        ):
                            raise QuiescenceError(
                                receipt.detail,
                                receipt=receipt,
                            )
                if isinstance(new_channel, str):
                    # A save during drain can supersede the pre-stop snapshot.
                    pending = self._config_apply_targets.get(key)
                    if config_loader is not None and pending is not None:
                        config = pending.workspace_config
                    cfg = channel_cfg_for_key(config, key)
                    applied: dict[str, Any] | None = None
                    if cfg is None or not channel_enabled(cfg):
                        self._sync_projector_binding(key, old, None)
                        applied = canonicalize_channel_config(cfg)
                        self._applied_channel_configs[key] = applied
                    else:
                        try:
                            await self.start_one(
                                key,
                                config,
                                replace_from=old,
                            )
                        except Exception as exc:
                            if mark_applied and self._workspace_is_active():
                                await self._rollback_failed_channel_start(
                                    key,
                                    old,
                                    self._applied_channel_configs.get(key, {}),
                                    canonicalize_channel_config(cfg),
                                    workspace_config=config,
                                    show_tool_details=(
                                        pending.show_tool_details
                                        if pending is not None
                                        else None
                                    ),
                                    forced=False,
                                    interrupted_count=0,
                                    error=exc,
                                )
                            raise
                        applied = self._applied_channel_configs.get(key)
                    if applied is not None:
                        self._sync_workspace_channel_config(key, applied)
                    if config_loader is not None:
                        latest_cfg = await run_sync_io(config_loader)
                        latest_target = canonicalize_channel_config(
                            channel_cfg_for_key(latest_cfg, key),
                        )
                        if latest_target != applied:
                            reconcile_local = latest_cfg
                    if mark_applied and reconcile_local is None:
                        self._config_apply_statuses[key] = ChannelApplyStatus(
                            state="applied",
                            mode="graceful_replace",
                        )
                else:
                    # Legacy object callers register under lifecycle_lock,
                    # then await startup off-lock so stop/unload never block.
                    async with lifecycle_lock:
                        self.channels.append(new_channel)
                        self._attach_runtime(new_channel)
                        if self._workspace is not None:
                            new_channel.set_workspace(
                                self._workspace,
                                self._command_registry,
                            )
                        self._bind_enqueue(new_channel)
                        try:
                            self._reserve_channel_auth(new_channel)
                            self._sync_projector_binding(key, old, new_channel)
                            handle = self._channel_handle(new_channel)
                            self._channel_targets[key] = _ChannelTargetState(
                                key=key,
                                status=f"pending",
                                stage=f"registered",
                                handle=handle,
                                config_snapshot=canonicalize_channel_config(
                                    channel_cfg_for_key(
                                        workspace_config
                                        or self._workspace_config,
                                        key,
                                    ),
                                ),
                                started_at=asyncio.get_running_loop().time(),
                            )
                        except BaseException:
                            await run_async_to_completion(
                                self._stop_one_unlocked(
                                    key,
                                    expected_channel=new_channel,
                                ),
                            )
                            raise
                    await self._start_registered(self._channel_targets[key])
            return reconcile_local

        switch_task = asyncio.create_task(_do_replace())
        switches = self._active_switch_tasks.setdefault(key, set())
        switches.add(switch_task)
        try:
            reconcile_cfg = await switch_task
        finally:
            switches.discard(switch_task)
            if not switches:
                del self._active_switch_tasks[key]
        if reconcile_cfg is not None:
            await self.apply_channel_config(
                key,
                reconcile_cfg,
                drain_wait_timeout=_CHANNEL_DRAIN_TIMEOUT,
            )
            follow_up = self._config_apply_tasks.get(key)
            if follow_up is not None:
                await asyncio.gather(follow_up, return_exceptions=True)
            status = self._config_apply_statuses.get(key)
            if status is not None and status.state == "failed":
                raise RuntimeError(
                    status.error or f"Channel '{key}' reload failed",
                )
        elif mark_applied:
            lingering = self._config_apply_targets.get(key)
            if lingering is not None:
                lingering.wake.set()
                await asyncio.sleep(0)

    def _resolve_agent_language(self, workspace_config: Any = None) -> str:
        language = getattr(workspace_config, "language", None)
        if language:
            self._agent_language = str(language)
            return self._agent_language
        ws_cfg = getattr(self._workspace, "_config", None)
        ws_lang = getattr(ws_cfg, "language", None)
        if ws_lang:
            self._agent_language = str(ws_lang)
        return self._agent_language

    def _build_single_channel_config(
        self,
        workspace_config: Any,
        key: str,
        channel_cfg: dict[str, Any],
        *,
        show_tool_details: bool | None = None,
    ) -> Any:
        """Build an isolated config object scoped to one channel key."""
        payload = deepcopy(channel_cfg)
        if key == "console":
            payload.setdefault("media_dir", None)
        agent_id = getattr(workspace_config, "id", None)
        if agent_id is None and self._workspace is not None:
            agent_id = getattr(self._workspace, "agent_id", None)
        effective_details = show_tool_details
        if effective_details is None:
            effective_details = getattr(
                workspace_config,
                "show_tool_details",
                None,
            )
        if effective_details is None:
            effective_details = getattr(
                self._workspace_config,
                "show_tool_details",
                None,
            )
        return SimpleNamespace(
            id=agent_id,
            language=self._resolve_agent_language(workspace_config),
            show_tool_details=effective_details,
            channels={key: payload},
        )

    def get_applied_channel_configs(self) -> dict[str, dict[str, Any]]:
        """Return a copy of canonical per-channel applied snapshots."""
        return {
            key: deepcopy(value)
            for key, value in self._applied_channel_configs.items()
        }

    def config_for_restore(self, key: str) -> Any:
        """Return isolated config for *key* from its last applied snapshot."""
        applied = self._applied_channel_configs.get(key)
        if applied is None:
            return self._workspace_config
        return self._build_single_channel_config(
            self._workspace_config,
            key,
            applied,
        )

    def reconcile_failed_targets(
        self,
        new_channels: dict[str, dict[str, Any]],
    ) -> set[str]:
        """Clear failed markers when config moves away; return recovery keys."""
        recovery_keys: set[str] = set()
        for key, failed_cfg in list(self._failed_target_configs.items()):
            target_cfg = canonicalize_channel_config(new_channels.get(key))
            if target_cfg == failed_cfg:
                continue
            self._failed_target_configs.pop(key, None)
            running = self.has_channel(key)
            if bool(target_cfg.get("enabled", False)) and not running:
                recovery_keys.add(key)
            elif target_cfg == self._applied_channel_configs.get(key):
                status = self._config_apply_statuses.get(key)
                if status is not None and status.state == "failed":
                    self._config_apply_statuses[key] = ChannelApplyStatus(
                        state="idle",
                        mode="none",
                    )
        return recovery_keys

    def get_config_apply_status(self, key: str) -> dict[str, Any]:
        """Return observable single-channel config apply state for *key*."""
        status = self._config_apply_statuses.get(key)
        if status is None:
            return ChannelApplyStatus().to_dict()
        return status.to_dict()

    def has_pending_config_applies(self) -> bool:
        """Return True if any background single-channel apply is active."""
        return any(
            not task.done() for task in self._config_apply_tasks.values()
        )

    def snapshot_pending_config_deadlines(self) -> dict[str, float]:
        """Return monotonic deadlines for tasks still waiting to drain."""
        return {
            key: target.deadline
            for key, target in self._config_apply_targets.items()
            if target.phase == "waiting_drain"
            and (task := self._config_apply_tasks.get(key)) is not None
            and not task.done()
        }

    async def cancel_pending_config_applies(
        self,
        keys: Collection[str] | None = None,
    ) -> None:
        """Cancel and await pending background single-channel apply tasks."""
        target_keys = (
            list(self._config_apply_tasks)
            if keys is None
            else [k for k in keys if k in self._config_apply_tasks]
        )
        tasks: list[asyncio.Task[None]] = []
        current = asyncio.current_task()
        for key in target_keys:
            task = self._config_apply_tasks.pop(key, None)
            self._config_apply_targets.pop(key, None)
            if task is not None and task is not current and not task.done():
                task.cancel()
                tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _is_channel_busy(
        self,
        key: str,
        *,
        channel_handoff: bool = True,
    ) -> bool:
        """Return True if *key* currently has any in-flight host work."""
        if self._channel_enqueue_tasks(key):
            return True
        if self._channel_debounce_tasks(self._find_channel(key)):
            return True
        if (
            self._queue_manager is not None
            and self._queue_manager.has_pending_for_channel(key)
        ):
            return True
        sessions = getattr(self._workspace, "sessions", None)
        if sessions is not None:
            tasks = await sessions.snapshot_active_tasks(
                owner=self._workspace,
                channel_id=key,
                channel_handoff=channel_handoff,
            )
            if tasks:
                return True
        return False

    def has_channel(self, key: str) -> bool:
        """Return True if *key* currently has an active channel owner."""
        return self._find_channel(key) is not None

    def seed_applied_channel_configs(self, workspace_config: Any) -> None:
        """Initialize per-channel applied snapshots when still empty."""
        if not self._applied_channel_configs and workspace_config is not None:
            self._applied_channel_configs = canonicalize_channels_map(
                workspace_config,
            )

    def _workspace_is_active(self) -> bool:
        """Return False if this manager or owning workspace is retiring."""
        if self._stopping:
            return False
        ws = self._workspace
        ws_manager = getattr(ws, "_manager", None) if ws is not None else None
        if ws_manager is None:
            return True
        is_restoring_fn = getattr(ws_manager, "is_agent_restoring", None)
        restoring = bool(
            callable(is_restoring_fn)
            and is_restoring_fn(ws.agent_id),  # pylint: disable=not-callable
        )
        agents = getattr(ws_manager, "agents", None)
        replaced = (
            isinstance(agents, dict) and agents.get(ws.agent_id) is not ws
        )
        return not (
            getattr(ws_manager, "_closing", False)
            or restoring
            or ws.agent_id in getattr(ws_manager, "_uninstalling_agents", ())
            or replaced
        )

    def _sync_workspace_channel_config(
        self,
        key: str,
        applied_cfg: dict[str, Any],
    ) -> None:
        """Update only *key* on ws._config.channels, preserving siblings."""
        ws_cfg = getattr(self._workspace, "_config", None)
        channels: Any = getattr(ws_cfg, "channels", None)
        if channels is None:
            return
        if isinstance(channels, dict):
            dict.__setitem__(channels, key, deepcopy(applied_cfg))
            return
        raw_fields = getattr(type(channels), "model_fields", None)
        if not isinstance(raw_fields, dict):
            return
        field_info = dict(raw_fields).get(key)
        try:
            if field_info is not None:
                field_type = getattr(field_info, "annotation", None)
                if field_type is not None and hasattr(
                    field_type,
                    "model_validate",
                ):
                    validated = field_type.model_validate(
                        deepcopy(applied_cfg),
                    )
                    setattr(channels, key, validated)
                    return
            setattr(channels, key, deepcopy(applied_cfg))
        except Exception:  # noqa: BLE001
            logger.debug(
                f"Skipping ws._config.channels sync for channel={key}",
            )

    async def _apply_host_config_to_channel(
        self,
        channel: BaseChannel,
        target_cfg: dict[str, Any],
        *,
        show_tool_details: bool | None = None,
    ) -> None:
        """Apply verified host-only fields in place without restart."""
        context = self._start_contexts.get(channel)
        if context is not None:
            context.validate(self, channel)
        if isinstance(channel, IsolatedChannelProxy):
            await channel.apply_host_config_async(
                target_cfg,
                show_tool_details=show_tool_details,
            )
        else:
            channel.apply_host_config(
                target_cfg,
                show_tool_details=show_tool_details,
            )
        applied = deepcopy(target_cfg)
        self._applied_channel_configs[channel.channel] = applied
        self._sync_workspace_channel_config(channel.channel, applied)
        if context is not None:
            context.accept_host_config(channel)
            self._channel_targets[channel.channel].config_snapshot = applied
        self._failed_target_configs.pop(channel.channel, None)
        self._config_apply_statuses[channel.channel] = ChannelApplyStatus(
            state="applied",
            mode="hot_apply",
        )

    async def _try_hot_apply_locked(
        self,
        key: str,
        *,
        target_cfg: dict[str, Any],
        show_tool_details: bool | None = None,
    ) -> str | None:
        """Apply host-only fields under the channel lifecycle lock.

        Re-checks the active owner and applied snapshot after acquiring the
        lock so hot updates during a concurrent restart land on the final
        instance. Returns ``"hot_apply"`` or ``"noop"`` when resolved, or
        ``None`` when a Layer B replace is now required.
        """
        switch_lock = self._channel_switch_locks.setdefault(
            key,
            asyncio.Lock(),
        )
        lock = self._channel_lifecycle_locks.setdefault(key, asyncio.Lock())
        async with switch_lock:
            async with lock:
                if self._stopping:
                    return f"noop"
                channel = self._find_channel(key)
                applied_cfg = self._applied_channel_configs.get(
                    key,
                    canonicalize_channel_config(None),
                )
                action = classify_channel_change(
                    key,
                    applied_cfg=applied_cfg,
                    target_cfg=target_cfg,
                    is_running=channel is not None,
                )
                if action == f"noop":
                    return f"noop"
                if action == f"hot_apply" and channel is not None:
                    await self._apply_host_config_to_channel(
                        channel,
                        target_cfg,
                        show_tool_details=show_tool_details,
                    )
                    logger.info(
                        f"Applied host-only config in place for channel={key}",
                    )
                    return f"hot_apply"
        return None

    async def _coalesce_pending_channel_config(
        self,
        key: str,
        pending: _PendingChannelTarget,
        *,
        target_cfg: dict[str, Any],
        applied_cfg: dict[str, Any],
        workspace_config: Any,
        show_tool_details: bool | None,
        channel: BaseChannel | None,
    ) -> str:
        """Update or cancel an active pending apply task for *key*."""
        # A restart's disk recheck does not supply the global display flag.
        if show_tool_details is None:
            show_tool_details = pending.show_tool_details
        if (
            pending.target_cfg == target_cfg
            and pending.show_tool_details == show_tool_details
        ):
            return "noop"
        pending.target_cfg = target_cfg
        pending.workspace_config = workspace_config
        pending.show_tool_details = show_tool_details
        pending.revision += 1
        if self._failed_target_configs.get(key) != target_cfg:
            self._failed_target_configs.pop(key, None)

        action = classify_channel_change(
            key,
            applied_cfg=applied_cfg,
            target_cfg=target_cfg,
            is_running=channel is not None,
        )
        if pending.phase == "waiting_drain" and action == "noop":
            await self.cancel_pending_config_applies({key})
            self._config_apply_statuses[key] = ChannelApplyStatus(
                state="idle",
                mode="none",
            )
            return "cancelled"
        if (
            pending.phase == "waiting_drain"
            and action == "hot_apply"
            and channel is not None
        ):
            await self.cancel_pending_config_applies({key})
            locked_result = await self._try_hot_apply_locked(
                key,
                target_cfg=target_cfg,
                show_tool_details=show_tool_details,
            )
            if locked_result is not None:
                return locked_result
            return await self.apply_channel_config(
                key,
                workspace_config,
                show_tool_details=show_tool_details,
            )
        pending.wake.set()
        return "coalesced"

    async def apply_channel_config(
        self,
        key: str,
        workspace_config: Any,
        *,
        show_tool_details: bool | None = None,
        drain_wait_timeout: float | None = None,
    ) -> str:
        """Apply one channel's updated configuration via Layer A or Layer B.

        Returns one of ``"noop"``, ``"hot_apply"``, ``"scheduled"``,
        ``"coalesced"``, or ``"cancelled"``.
        """
        if self._stopping:
            return "noop"
        target_cfg = canonicalize_channel_config(
            channel_cfg_for_key(workspace_config, key),
        )
        applied_cfg = self._applied_channel_configs.get(
            key,
            canonicalize_channel_config(None),
        )
        channel = self._find_channel(key)

        existing_task = self._config_apply_tasks.get(key)
        pending = self._config_apply_targets.get(key)
        if (
            existing_task is not None
            and not existing_task.done()
            and pending is not None
        ):
            return await self._coalesce_pending_channel_config(
                key,
                pending,
                target_cfg=target_cfg,
                applied_cfg=applied_cfg,
                workspace_config=workspace_config,
                show_tool_details=show_tool_details,
                channel=channel,
            )

        if self._failed_target_configs.get(key) == target_cfg:
            return "noop"
        self._failed_target_configs.pop(key, None)

        action = classify_channel_change(
            key,
            applied_cfg=applied_cfg,
            target_cfg=target_cfg,
            is_running=channel is not None,
        )
        if action == "noop":
            status = self._config_apply_statuses.get(key)
            if status is not None and status.state == "waiting_drain":
                self._config_apply_statuses[key] = ChannelApplyStatus(
                    state="idle",
                    mode="none",
                )
            return "noop"
        if action == "hot_apply" and channel is not None:
            locked_result = await self._try_hot_apply_locked(
                key,
                target_cfg=target_cfg,
                show_tool_details=show_tool_details,
            )
            if locked_result is not None:
                return locked_result

        wait_budget = (
            CHANNEL_CONFIG_DRAIN_WAIT_TIMEOUT
            if drain_wait_timeout is None
            else max(0.0, float(drain_wait_timeout))
        )
        target = _PendingChannelTarget(
            key=key,
            target_cfg=target_cfg,
            workspace_config=workspace_config,
            show_tool_details=show_tool_details,
            deadline=time.monotonic() + wait_budget,
            deadline_epoch=time.time() + wait_budget,
            wait_budget=wait_budget,
        )
        self._config_apply_targets[key] = target
        self._config_apply_statuses[key] = ChannelApplyStatus(
            state="waiting_drain",
            mode="graceful_replace",
            deadline_at=target.deadline_epoch,
        )
        self._config_apply_tasks[key] = asyncio.create_task(
            self._run_channel_config_apply(key),
            name=f"channel_config_apply_{key}",
        )
        return "scheduled"

    async def _force_interrupt_channel(
        self,
        key: str,
        old: BaseChannel,
    ) -> int:
        """Forcibly interrupt in-flight work for *key* after drain expiry."""
        self._close_ingress(old)

        # Cancel pending debounce timers and enqueue tasks for this channel.
        debounce_tasks = self._channel_debounce_tasks(old)
        enqueue_tasks = self._channel_enqueue_tasks(key)
        for task in (*debounce_tasks, *enqueue_tasks):
            if not task.done() and not task.cancelling():
                task.cancel()
        prelim = list(debounce_tasks | enqueue_tasks)
        if prelim:
            await asyncio.wait(prelim, timeout=1.0)

        # Drain queued items and cancel queue consumers for *key*.
        queue_interrupted = 0
        queue_settled = True
        if self._queue_manager is not None:
            (
                queue_interrupted,
                queue_settled,
            ) = await self._queue_manager.cancel_channel(
                key,
                grace_timeout=CHANNEL_FORCE_CANCEL_GRACE_TIMEOUT,
            )

        # Stop producers after ingress closes so a final admission cannot
        # escape the snapshot. Session owners also retire tools and successors.
        sessions = getattr(self._workspace, "sessions", None)
        barriers = set()
        if sessions is not None:
            barriers = await sessions.begin_owned_stop(
                self._workspace,
                CancelReason.SHUTDOWN,
                channel_id=key,
            )

        sessions_settled = True
        if barriers:
            _, pending_sessions = await asyncio.wait(
                barriers,
                timeout=CHANNEL_FORCE_CANCEL_GRACE_TIMEOUT,
            )
            sessions_settled = not pending_sessions

        # If tasks remain blocked (e.g. shielded RPC inside _response_scope),
        # stop the worker transport so hanging RPC calls fail fast and allow
        # stream_query settlement to finish.
        if (not queue_settled or not sessions_settled) and isinstance(
            old,
            IsolatedChannelProxy,
        ):
            logger.warning(
                f"Channel {key} forced interrupt unblocking hung transport",
            )
            await old.force_stop_transport()
            if self._queue_manager is not None:
                (
                    extra_q,
                    queue_settled,
                ) = await self._queue_manager.cancel_channel(
                    key,
                    grace_timeout=CHANNEL_FORCE_POST_STOP_TIMEOUT,
                )
                queue_interrupted = max(queue_interrupted, extra_q)
            if barriers:
                await asyncio.wait(
                    barriers,
                    timeout=CHANNEL_FORCE_POST_STOP_TIMEOUT,
                )

        interrupted = max(queue_interrupted, len(barriers))
        logger.warning(
            f"Channel {key} drain deadline expired: "
            f"interrupted={interrupted} queue_settled={queue_settled}",
        )
        return interrupted

    async def _wait_channel_idle_or_expire(
        self,
        key: str,
        pending: _PendingChannelTarget,
    ) -> tuple[str, bool]:
        """Wait for *key* to become idle or expire its drain deadline.

        Returns ``("done", False)`` when resolved without replacement, or
        ``("switch", forced)`` when ready to swap the channel.
        """
        pending.phase = "waiting_drain"
        while self._workspace_is_active():
            applied_cfg = self._applied_channel_configs.get(
                key,
                canonicalize_channel_config(None),
            )
            channel = self._find_channel(key)
            action = classify_channel_change(
                key,
                applied_cfg=applied_cfg,
                target_cfg=pending.target_cfg,
                is_running=channel is not None,
            )
            if action == "noop":
                status = self._config_apply_statuses.get(key)
                if status is None or status.state != "applied":
                    self._config_apply_statuses[key] = ChannelApplyStatus(
                        state="idle",
                        mode="none",
                    )
                return "done", False
            if action == "hot_apply" and channel is not None:
                locked_result = await self._try_hot_apply_locked(
                    key,
                    target_cfg=pending.target_cfg,
                    show_tool_details=pending.show_tool_details,
                )
                if locked_result is not None:
                    return "done", False
            if not await self._is_channel_busy(key, channel_handoff=True):
                return "switch", False
            remaining = pending.deadline - time.monotonic()
            if remaining <= 0:
                return "switch", True
            self._config_apply_statuses[key] = ChannelApplyStatus(
                state="waiting_drain",
                mode="graceful_replace",
                deadline_at=pending.deadline_epoch,
            )
            pending.wake.clear()
            try:
                await asyncio.wait_for(
                    pending.wake.wait(),
                    timeout=min(CHANNEL_DRAIN_POLL_INTERVAL, remaining),
                )
            except asyncio.TimeoutError:
                pass
        return "done", False

    async def _run_channel_config_apply(self, key: str) -> None:
        """Background coordinator waiting for idle then applying *key*."""
        try:
            while True:
                pending = self._config_apply_targets.get(key)
                if pending is None or not self._workspace_is_active():
                    return
                step, forced = await self._wait_channel_idle_or_expire(
                    key,
                    pending,
                )
                if step == "done":
                    return
                pending.phase = "switching"
                started_revision = pending.revision
                outcome = await self._execute_channel_replace(
                    key,
                    pending,
                    forced=forced,
                )
                if outcome == "retry_wait":
                    pending.phase = "waiting_drain"
                    continue
                latest = self._config_apply_targets.get(key)
                if (
                    latest is not None
                    and latest.revision != started_revision
                    and not self._stopping
                ):
                    latest.phase = "waiting_drain"
                    latest.deadline = time.monotonic() + latest.wait_budget
                    latest.deadline_epoch = time.time() + latest.wait_budget
                    continue
                return
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                f"Channel {key} background config apply failed",
            )
            existing_status = self._config_apply_statuses.get(key)
            if existing_status is None or existing_status.state != "failed":
                self._config_apply_statuses[key] = ChannelApplyStatus(
                    state="failed",
                    mode="graceful_replace",
                    error=str(exc),
                )
        finally:
            current = asyncio.current_task()
            if self._config_apply_tasks.get(key) is current:
                self._config_apply_tasks.pop(key, None)
                self._config_apply_targets.pop(key, None)

    async def _stop_old_for_config_replace(
        self,
        key: str,
        old: BaseChannel,
        pending: _PendingChannelTarget,
        target_cfg: dict[str, Any],
        forced: bool,
    ) -> tuple[str, bool, int]:
        """Drain or forcibly interrupt and stop *old* for config swap."""
        from ...plugins.lifecycle import QuiescenceError
        from ...utils.io_utils import run_async_to_completion

        interrupted = 0
        if not forced:
            remaining = max(0.0, pending.deadline - time.monotonic())
            self._close_ingress(old)
            drain_budget = min(_CHANNEL_DRAIN_TIMEOUT, max(0.1, remaining))
            if not await self._drain_channel(
                key,
                drain_budget,
                channel_handoff=True,
            ):
                if time.monotonic() < pending.deadline:
                    self._bind_enqueue(old)
                    return "retry_wait", False, 0
                forced = True
        if forced:
            interrupted = await self._force_interrupt_channel(key, old)

        receipt = await run_async_to_completion(
            self._stop_one_unlocked(
                key,
                channel_handoff=True,
                allow_rebind=not forced,
            ),
        )
        if not receipt.stopped and not await self._retire_reaped_channel(
            old,
            receipt,
        ):
            self._failed_target_configs[key] = target_cfg
            self._config_apply_statuses[key] = ChannelApplyStatus(
                state="failed",
                mode="forced_replace" if forced else "graceful_replace",
                interrupted_count=interrupted,
                rolled_back=False,
                error=receipt.detail or "CHANNEL_STOP_INCOMPLETE",
            )
            raise QuiescenceError(receipt.detail, receipt=receipt)
        return "stopped", forced, interrupted

    async def _rollback_failed_channel_start(
        self,
        key: str,
        old: BaseChannel | None,
        previous_applied: dict[str, Any],
        target_cfg: dict[str, Any],
        *,
        workspace_config: Any,
        show_tool_details: bool | None,
        forced: bool,
        interrupted_count: int,
        error: Exception,
    ) -> None:
        """Attempt rollback to *previous_applied* after a failed swap start."""
        rolled_back = False
        if (
            old is not None
            and previous_applied != target_cfg
            and channel_enabled(previous_applied)
        ):
            rollback_config = self._build_single_channel_config(
                workspace_config,
                key,
                previous_applied,
                show_tool_details=show_tool_details,
            )
            try:
                await self.start_one(
                    key,
                    rollback_config,
                    replace_from=old,
                )
                rolled_back = True
                self._applied_channel_configs[key] = previous_applied
            except Exception as rb_exc:  # noqa: BLE001
                logger.error(
                    f"Channel {key} rollback start also failed "
                    f"({type(rb_exc).__name__}): {rb_exc}",
                )
                self._sync_projector_binding(key, old, None)
        else:
            self._sync_projector_binding(key, old, None)
        self._failed_target_configs[key] = target_cfg
        self._config_apply_statuses[key] = ChannelApplyStatus(
            state="failed",
            mode="forced_replace" if forced else "graceful_replace",
            interrupted_count=interrupted_count,
            rolled_back=rolled_back,
            error=str(error),
        )

    async def _execute_channel_replace(
        self,
        key: str,
        pending: _PendingChannelTarget,
        *,
        forced: bool,
    ) -> str:
        """Stop old generation if any and start the new single-channel cfg."""
        target_cfg = deepcopy(pending.target_cfg)
        workspace_config = pending.workspace_config
        show_tool_details = pending.show_tool_details
        switch_lock = self._channel_switch_locks.setdefault(
            key,
            asyncio.Lock(),
        )
        lifecycle_lock = self._channel_lifecycle_locks.setdefault(
            key,
            asyncio.Lock(),
        )
        interrupted_count = 0

        async with switch_lock:
            if not self._workspace_is_active():
                return "done"
            # A manual restart may have tried this save while we waited.
            if self._failed_target_configs.get(key) == target_cfg:
                return "done"
            old = self._find_channel(key)
            previous_applied = deepcopy(
                self._applied_channel_configs.get(
                    key,
                    canonicalize_channel_config(None),
                ),
            )
            if (
                classify_channel_change(
                    key,
                    applied_cfg=previous_applied,
                    target_cfg=target_cfg,
                    is_running=old is not None,
                )
                == "noop"
            ):
                return "done"

            self._config_apply_statuses[key] = ChannelApplyStatus(
                state="switching",
                mode="forced_replace" if forced else "graceful_replace",
                deadline_at=pending.deadline_epoch,
            )

            if old is not None:
                async with lifecycle_lock:
                    (
                        stop_state,
                        forced,
                        interrupted_count,
                    ) = await self._stop_old_for_config_replace(
                        key,
                        old,
                        pending,
                        target_cfg,
                        forced,
                    )
                if stop_state == "retry_wait":
                    return "retry_wait"

            mode = "forced_replace" if forced else "graceful_replace"
            if not channel_enabled(target_cfg):
                self._sync_projector_binding(key, old, None)
                self._applied_channel_configs[key] = target_cfg
                self._sync_workspace_channel_config(key, target_cfg)
                self._failed_target_configs.pop(key, None)
                self._config_apply_statuses[key] = ChannelApplyStatus(
                    state="applied",
                    mode=mode,
                    interrupted_count=interrupted_count,
                )
                return "done"

            effective_config = self._build_single_channel_config(
                workspace_config,
                key,
                target_cfg,
                show_tool_details=show_tool_details,
            )
            try:
                await self.start_one(
                    key,
                    effective_config,
                    replace_from=old,
                )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    f"Channel {key} failed to start with new config "
                    f"({type(exc).__name__}): {exc}",
                )
                await self._rollback_failed_channel_start(
                    key,
                    old,
                    previous_applied,
                    target_cfg,
                    workspace_config=workspace_config,
                    show_tool_details=show_tool_details,
                    forced=forced,
                    interrupted_count=interrupted_count,
                    error=exc,
                )
                return "done"

            self._applied_channel_configs[key] = target_cfg
            self._sync_workspace_channel_config(key, target_cfg)
            self._failed_target_configs.pop(key, None)
            self._config_apply_statuses[key] = ChannelApplyStatus(
                state="applied",
                mode=mode,
                interrupted_count=interrupted_count,
            )
            return "done"

    async def send_event(
        self,
        *,
        channel: str,
        user_id: str,
        session_id: str,
        event: Any,
        meta: Optional[Dict[str, Any]] = None,
        dispatched: Optional[Dict[str, Any]] = None,
    ) -> None:
        ch = await self.get_channel(channel)
        if not ch:
            raise KeyError(f"channel not found: {channel}")
        merged_meta = dict(meta or {})
        merged_meta["session_id"] = session_id
        merged_meta["user_id"] = user_id
        bot_prefix = getattr(ch, "bot_prefix", None) or getattr(
            ch,
            "_bot_prefix",
            None,
        )
        if bot_prefix and "bot_prefix" not in merged_meta:
            merged_meta["bot_prefix"] = bot_prefix
        dispatch_kwargs: Dict[str, Any] = {
            "user_id": user_id,
            "session_id": session_id,
            "event": event,
            "meta": merged_meta,
        }
        # ``dispatched`` belongs to BaseChannel's signature, but a channel
        # overriding ``send_event`` with the older form rejects it — passing
        # it unconditionally turned every ordinary call into a ``TypeError``
        # for those channels. Hand it over only where it is declared; such a
        # channel then simply sends its notices without the per-turn
        # deduplication it never had.
        if dispatched is not None and _accepts_dispatched(ch):
            dispatch_kwargs["dispatched"] = dispatched
        await ch.send_event(**dispatch_kwargs)

    async def send_text(
        self,
        *,
        channel: str,
        user_id: str,
        session_id: str,
        text: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Send plain text to a specific channel
        (used for scheduled jobs like task_type='text').
        """
        ch = await self.get_channel(channel.lower())
        if not ch:
            raise KeyError(f"channel not found: {channel}")

        # Convert (user_id, session_id) into the channel-specific target handle
        to_handle = ch.to_handle_from_target(
            user_id=user_id,
            session_id=session_id,
        )
        ch_name = getattr(ch, "channel", channel)
        logger.info(
            f"channel send_text: channel={ch_name} chars={len(text)} "
            f"target_resolved={bool(to_handle)}",
        )

        # Keep the same behavior as the agent pipeline:
        # if the channel has a fixed bot prefix, merge it into meta so
        # send_content_parts can use it.
        merged_meta = dict(meta or {})
        bot_prefix = getattr(ch, "bot_prefix", None) or getattr(
            ch,
            "_bot_prefix",
            None,
        )
        if bot_prefix and "bot_prefix" not in merged_meta:
            merged_meta["bot_prefix"] = bot_prefix
        merged_meta["session_id"] = session_id
        merged_meta["user_id"] = user_id

        # Send as content parts (single text part; use TextContent so channel
        # getattr(p, "type") / getattr(p, "text") work)
        await ch.send_content_parts(
            to_handle,
            [TextContent(type=ContentType.TEXT, text=text)],
            merged_meta,
        )
