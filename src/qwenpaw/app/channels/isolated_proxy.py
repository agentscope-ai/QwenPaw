# -*- coding: utf-8 -*-
# pylint: disable=unused-argument
"""SDK-free BaseChannel adapter for an explicitly owned channel process."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from functools import partial
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import tempfile
import time
import uuid

from qwenpaw.channel_protocol.errors import (
    RPC_LIFECYCLE_ERROR,
    RPC_RESPONSE_OPEN_FAILED,
    RpcError,
    ProtocolValidationError,
)
from qwenpaw.channel_protocol.host import (
    SharedEndpointAuthority,
    SharedEndpointService,
)
from qwenpaw.channel_protocol.rpc import JSONRPC_INTERNAL_ERROR
from qwenpaw.channel_protocol.normalization import normalize_inbound_event
from qwenpaw.channel_protocol.completed_text import project_completed_text
from ...channel_protocol.outbound_budget import remaining_send_timeout
from ...channel_protocol.targets import (
    decode_reply_target,
    encode_reply_target,
)
from qwenpaw.channel_protocol.response_policy import (
    ResponsePolicy,
    SendFormatPolicy,
)
from qwenpaw.channel_protocol.models import (
    PREPARE_LIFECYCLE_CAPABILITY,
    CONTENT_SOURCE_CAPABILITY,
    SEMANTIC_PARTS_CAPABILITY,
    STRUCTURED_PARTS_CAPABILITY,
    RAW_COMPLETED_TEXT_CAPABILITY,
    UNKNOWN_ACTOR_CAPABILITY,
    APPROVAL_RESOLUTION_CAPABILITY,
    TEXT_MERGE_CAPABILITY,
    AUTH_QRCODE_CAPABILITY,
    RUN_EVENTS_CAPABILITY,
    AuthRequiredParams,
    ApprovalCardParams,
    ApprovalResolutionParams,
    validate_content_part,
    DeliveryState,
    EventBatchAck,
    EventBatchParams,
    HostStateParams,
    IdentityParams,
    OutboundResult,
    RejectedEvent,
)
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.schemas import Message, AgentRequest, ContentType, RunStatus
from qwenpaw.utils.io_utils import (
    get_path_lock,
    run_async_to_completion,
    run_sync_io,
)
from qwenpaw.utils.outbound_media import update_outbound_media
from ...exceptions import ReplyDeliveryError
from .base import BaseChannel, ReplyText, native_reply_text
from .config_apply import HOST_ONLY_HOT_APPLY_FIELDS
from ..sessions.runtime import current_run
from .process_supervisor import ChannelCallUnknown, ChannelProcess, LaunchSpec
from .renderer import ChannelDisplayConfig

logger = logging.getLogger(__name__)

_STATE_MAX_BYTES = 1024 * 1024
_STATE_MAX_KEYS = 64
_TEXT_MERGE_MAX_RESPONSES = 128
_TEXT_MERGE_MAX_BYTES = 768 * 1024
_RUN_NOTIFICATION_TIMEOUT = 12.0
_DEBOUNCE_ROUTE_LOG_THRESHOLD = 32
_DEBOUNCE_ROUTE_LOG_INTERVAL = 60.0


def _rpc_result_unknown(error):
    if not isinstance(error.data, dict):
        return False
    return (error.code, error.data.get("reason_code")) in {
        (RPC_LIFECYCLE_ERROR, "PLATFORM_RESULT_UNKNOWN"),
        (JSONRPC_INTERNAL_ERROR, "REQUEST_CANCELLED"),
    }


def _finish_result_unknown(error):
    return (
        isinstance(error, ChannelCallUnknown)
        and error.method == f"channel.response.finish"
    )


def _response_handles(meta):
    yield from meta.get("_merged_response_handles") or ()
    if meta.get("response_handle"):
        yield meta["response_handle"]


def _retained_response_handles(requests):
    return {
        handle
        for request in requests
        for handle in _response_handles(
            getattr(request, "channel_meta", None) or {},
        )
    }


def _approval_card_params(metadata):
    """Adapt host severity values to the validated approval wire contract."""
    severity = metadata.get("severity", "medium")
    if isinstance(severity, str):
        severity = severity.lower()
        if severity in {"info", "safe"}:
            severity = "medium"
    return ApprovalCardParams.from_mapping(
        {
            "request_id": metadata["approval_request_id"],
            "tool_name": metadata.get("tool_name", "tool"),
            "severity": severity,
        },
    ).to_mapping()


@dataclass
class _ResponseText:
    """One response's unacknowledged host text and owned asynchronous work."""

    to_handle: str
    meta: dict
    identity: dict
    fields: dict | None = None
    fragments: list[tuple[ReplyText | None, str]] = field(default_factory=list)
    separator: str = "\n"
    format_policy: SendFormatPolicy | None = None
    size: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    timer: asyncio.Task | None = None
    flush: asyncio.Task | None = None
    error: BaseException | None = None
    cleared_error: BaseException | None = None
    closed: bool = False


class ChannelDeliveryError(ReplyDeliveryError):
    """Expose a safe, determinate or uncertain platform operation result."""

    def __init__(self, result):
        self.state = result.state.value
        self.reason_code = result.reason_code or "PLATFORM_SEND_FAILED"
        self.side_effect_possible = self.state in {"unknown", "timeout"}
        self.retryable = bool(result.retryable)
        super().__init__(self.reason_code)


class _ChannelLifecycleError(ChannelDeliveryError):
    """A host lifecycle fence, never a recoverable platform delivery error."""


class _ResponseOpenDeliveryError(ChannelDeliveryError):
    """A closed, determinate refusal from this response.open RPC only."""

    def __init__(self, error):
        data = error.data
        if (
            not isinstance(data, dict)
            or set(data)
            != {"operation", "result", "continue_on_delivery_error"}
            or data["operation"] != "channel.response.open"
            or type(data["continue_on_delivery_error"]) is not bool
            or not isinstance(data["result"], dict)
            or set(data["result"])
            != {
                "delivery_id",
                "state",
                "reason_code",
                "retryable",
            }
        ):
            raise ProtocolValidationError("Invalid response open failure")
        result = OutboundResult.from_mapping(data["result"])
        if (
            result.state is not DeliveryState.FAILED
            or result.delivery_id != "unroutable"
            or not result.reason_code
        ):
            raise ProtocolValidationError(
                "Invalid response open failure result",
            )
        self.result = result
        self.continue_on_delivery_error = data["continue_on_delivery_error"]
        super().__init__(result)


class IsolatedChannelProxy(BaseChannel):
    """Keep queue, policy and Agent execution in the parent process."""

    @property
    def enabled(self):
        return self._enabled

    @enabled.setter
    def enabled(self, value):
        self._enabled = bool(value)
        service = getattr(self, "endpoint_service", None)
        if not self._enabled and service is not None:
            service.fence()

    @property
    def _ingress_open(self):
        return (
            self._endpoint_ingress_open
            and not self.channel_process.activation_pending
        )

    @_ingress_open.setter
    def _ingress_open(self, value):
        self._endpoint_ingress_open = bool(value)
        service = getattr(self, "endpoint_service", None)
        if not self._endpoint_ingress_open and service is not None:
            service.pause()

    @property
    def accepts_private_replies(self):
        return self.enabled and self._ingress_open

    def session_source(self):
        identity = self._identity()
        return identity.instance_id, str(identity.generation)

    def _normalize_event(self, event):
        payload = normalize_inbound_event(event)
        message_id = event.metadata.get("message_id")
        payload["meta"].update(
            _sdk_private_reply=(
                event.metadata.get("supports_private_reply") is True
                and event.event_kind == "message"
                and event.conversation["type"] == "dm"
                and bool(event.conversation["id"])
            ),
            _sdk_event_ids=[event.event_id],
            _sdk_message_ids=[
                message_id
                if isinstance(message_id, str) and message_id
                else event.event_id,
            ],
            _sdk_sender_id=event.sender_id,
            _sdk_acl_sender_id=event.acl_sender_id,
        )
        payload["content_parts"] = Message(
            content=payload["content_parts"],
        ).content
        return payload

    def __init__(
        self,
        process,
        *,
        launch_spec: LaunchSpec,
        descriptor: SharedChannelDescriptor,
        channel_process: ChannelProcess | None = None,
        workspace_dir: Path | None = None,
        on_reply_sent=None,
        display_config=None,
        connection_timeout: float | None = None,
    ):
        if connection_timeout is not None and (
            type(connection_timeout) not in (int, float)
            or not math.isfinite(connection_timeout)
            or connection_timeout <= 0
        ):
            raise ValueError("Connection timeout must be finite and positive")
        self._connection_timeout = connection_timeout
        if descriptor.channel_key != launch_spec.channel_key:
            raise ValueError("IDENTITY_MISMATCH")
        self.channel = descriptor.channel_key
        self.descriptor = descriptor
        config = dict(launch_spec.config)
        self.enabled = bool(
            launch_spec.enabled and config.get("enabled", True),
        )
        self.bot_prefix = str(config.get("bot_prefix") or "")
        super().__init__(
            process,
            on_reply_sent=on_reply_sent,
            display_config=display_config
            or ChannelDisplayConfig(
                **{
                    key: config[key]
                    for key in ChannelDisplayConfig.__dataclass_fields__
                    if key in config
                },
            ),
            **{
                key: config[key]
                for key in (
                    "dm_policy",
                    "group_policy",
                    "allow_from",
                    "deny_message",
                    "require_mention",
                    "no_text_debounce",
                    "streaming_enabled",
                    "access_control_dm",
                    "access_control_group",
                )
                if key in config
            },
        )
        self._workspace_dir = (
            Path(workspace_dir).expanduser().resolve()
            if workspace_dir
            else None
        )
        if self._workspace_dir:
            config.setdefault("workspace_dir", str(self._workspace_dir))
            config.setdefault("media_dir", str(self._workspace_dir / "media"))
        self._launch_spec = replace(
            launch_spec,
            config=config,
            enabled=self.enabled,
        )
        self.channel_process = channel_process or ChannelProcess()
        self._accepted = OrderedDict()
        self._admission_denials = OrderedDict()
        self._enqueue_async = None
        self._prepare_completed = False
        self._ingress_open = True
        self.last_stop_result = None
        self._owner_registry = None
        self._admission_wakeup = None
        self._state = {}
        state_path = self._state_path()
        self._state_lock = (
            get_path_lock(state_path)
            if state_path is not None
            else asyncio.Lock()
        )
        self._state_closed = False
        self._ingress_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._started = False
        self._response_context = ContextVar(
            f"channel_response_{id(self)}",
            default=None,
        )
        self._buffered_handles = {}
        self._buffered_ids = {}
        self._next_debounce_route_log = -math.inf
        self._text_merge = {}
        self._text_merge_bytes = 0
        self._text_merge_stopping = False
        self._last_diagnostic = None
        self.endpoint_service = SharedEndpointService(
            authority=SharedEndpointAuthority(
                channel_key=self.channel,
                instance_id=self._launch_spec.instance_id,
                source_revision=self._launch_spec.source_revision,
                capabilities=self.descriptor.capabilities,
                process=self.channel_process,
                enabled=lambda: self.enabled,
                ingress_open=lambda: self._ingress_open,
            ),
            plugin_id=self._launch_spec.plugin_id,
            workspace_id=self._launch_spec.workspace_id,
        )
        self.endpoint_service.register_rpc_methods(self.channel_process)
        self.channel_process.register_notification(
            "channel.diagnostic",
            self._diagnostic,
        )
        self.channel_process.register_notification(
            "channel.auth.required",
            self._auth_required,
        )
        self.channel_process.register_method("event.batch", self._event_batch)
        for operation in ("get", "put", "delete"):

            async def handle(params, request, operation=operation):
                return await self._host_state(operation, params)

            self.channel_process.register_method(
                "host.state." + operation,
                handle,
            )

        for operation in ("get", "put"):

            async def receipt(params, request, operation=operation):
                return await self._host_receipt(operation, params)

            self.channel_process.register_method(
                "host.receipt." + operation,
                receipt,
            )

    @classmethod
    def from_config(
        cls,
        process,
        config,
        on_reply_sent=None,
        display_config=None,
        no_text_debounce=True,
        *,
        launch_spec: LaunchSpec | None = None,
        descriptor: SharedChannelDescriptor | None = None,
        channel_process=None,
        workspace_dir=None,
    ):
        if launch_spec is None or descriptor is None:
            raise ValueError("CHANNEL_PREPARATION_REQUIRED")
        values = (
            config.model_dump()
            if hasattr(config, "model_dump")
            else dict(config)
        )
        values["no_text_debounce"] = no_text_debounce
        return cls(
            process,
            launch_spec=replace(launch_spec, config=values),
            descriptor=descriptor,
            channel_process=channel_process,
            workspace_dir=workspace_dir,
            on_reply_sent=on_reply_sent,
            display_config=display_config,
        )

    @property
    def supports_prepare(self) -> bool:
        """Whether this channel descriptor uses prepare-then-activate."""
        return PREPARE_LIFECYCLE_CAPABILITY in self.descriptor.capabilities

    def _identity(self):
        snapshot = self.channel_process.health_snapshot()
        return IdentityParams(
            self.channel,
            self._launch_spec.instance_id,
            snapshot["generation"] or self._launch_spec.generation,
        )

    def bind_dependency_usage(self, usage, lease):
        """Publish standard audit evidence to an already-bound exact lease."""
        self.channel_process.dependency_observer = (
            lambda snapshot: usage.observe(lease, snapshot)
        )

    def _check_identity(self, params):
        identity = self._identity()
        if any(
            getattr(params, key) != getattr(identity, key)
            for key in ("channel_key", "instance_id", "generation")
        ):
            raise ValueError("STALE_GENERATION")

    async def start(
        self,
        *,
        cold_start: bool = False,
        prepare_timeout: float | None = None,
    ):
        await self.start_prepare(
            cold_start=cold_start,
            prepare_timeout=prepare_timeout,
        )
        if self.enabled:
            await self.activate()

    async def start_prepare(
        self,
        *,
        cold_start: bool = False,
        prepare_timeout: float | None = None,
    ):
        """Prepare the worker before opening business I/O."""
        async with self._lifecycle_lock:
            if self._state_closed:
                result = self.last_stop_result
                if result and "HOST_STATE_IO_PENDING" in result.residual:
                    raise RuntimeError("HOST_STATE_IO_PENDING")
                if result is None or not self._stop_complete(result):
                    raise RuntimeError("CHANNEL_STOP_INCOMPLETE")
            if self._prepare_completed or not self.enabled:
                return
            if self._text_merge:
                raise RuntimeError("TEXT_MERGE_CLEANUP_PENDING")
            self._text_merge_stopping = False
            self._ingress_open = True
            generation = self.channel_process.health_snapshot()["generation"]
            if generation and self._owner_registry is not None:
                raise RuntimeError("CHANNEL_GENERATION_RETIRED")
            if generation:
                self._launch_spec = replace(
                    self._launch_spec,
                    generation=generation + 1,
                )
            runtime_spec = replace(
                self._launch_spec,
                verify_source_digest=False,
                enforce_startup_timeout=False,
            )
            try:
                if self._owner_registry is not None:
                    from ...plugins.dependency_gate import (
                        admit_shared_dependencies,
                    )

                    row = self._registration
                    settings = row.runtime_settings

                    async def audit():
                        return (
                            await self.channel_process.audit(runtime_spec)
                        ).snapshot

                    await admit_shared_dependencies(
                        audit,
                        plugin_id=row.plugin_id,
                        requirements_file=(
                            row.description_record.requirements_path
                        ),
                        usage_registry=self._owner_registry.dependency_usage,
                        admission_token=row.dependency_token,
                        targets=(
                            *settings.dependency_paths,
                            *(
                                (settings.dependency_install_target,)
                                if settings.dependency_install_target
                                else ()
                            ),
                        ),
                        read_only=True,
                    )
                self.last_stop_result = None
                self._state_closed = False
                await self.channel_process.start(runtime_spec)
            finally:
                if (
                    self._owner_registry is not None
                    and self.channel_process.dependency_snapshot is not None
                ):
                    self._owner_registry.dependency_usage.observe(
                        self._runtime_lease,
                        self.channel_process.dependency_snapshot,
                    )
            if self.supports_prepare:
                await self.channel_process.wait_prepared(
                    timeout=prepare_timeout,
                )
            elif not cold_start:
                timeout = self._connection_timeout
                if prepare_timeout is not None:
                    timeout = min(timeout or prepare_timeout, prepare_timeout)
                await self._wait_connected(timeout=timeout)
            self._prepare_completed = True

    async def activate(self, *, timeout: float = 5.0):
        """Authorize host writes, ingress, and network startup after commit."""
        async with self._lifecycle_lock:
            if not self.enabled or self._started:
                return
            if self._state_closed or not self._prepare_completed:
                raise RuntimeError(f"CHANNEL_NOT_PREPARED")
            if self.supports_prepare:
                # A lost reply does not undo activation in the worker.
                await self.channel_process.activate(timeout=timeout)
            self._started = True

    async def _wait_connected(self, *, timeout: float | None = None):
        if timeout is None:
            remaining = remaining_send_timeout()
            if remaining is not None:
                timeout = remaining
            else:
                timeout = (
                    self._launch_spec.startup_timeout
                    if self._connection_timeout is None
                    else self._connection_timeout
                )
        if timeout <= 0:
            raise TimeoutError(
                f"Channel '{self.channel}' connection wait budget exhausted",
            )
        started = time.monotonic()
        diagnostic = getattr(self.channel_process, "log_startup", None)

        def failed(reason):
            if not callable(diagnostic):
                return
            try:
                health = self.channel_process.health_snapshot()
                diagnostic(
                    "connection_failed",
                    reason=reason,
                    budget=timeout,
                    elapsed_ms=round((time.monotonic() - started) * 1000),
                    health={
                        key: health.get(key)
                        for key in (
                            "state",
                            "platform_state",
                            "last_error",
                            "pid",
                            "generation",
                            "returncode",
                            "log_bytes",
                        )
                    },
                )
            except Exception:
                pass

        try:
            async with asyncio.timeout(timeout):
                while True:
                    snapshot = self.channel_process.health_snapshot()
                    if (
                        self.channel_process.activation_pending
                        and snapshot[f"state"] == f"ready"
                    ):
                        failed(f"not_activated")
                        raise RuntimeError(f"CHANNEL_NOT_CONNECTED")
                    if (
                        snapshot["state"] == "ready"
                        and snapshot["platform_state"] == "connected"
                    ):
                        return
                    if snapshot["state"] != "ready" or snapshot[
                        "platform_state"
                    ] in {
                        "failed",
                        "disconnected",
                    }:
                        failed("state")
                        raise RuntimeError("CHANNEL_NOT_CONNECTED")
                    await asyncio.sleep(0.01)
        except TimeoutError as exc:
            failed("timeout")
            raise TimeoutError(
                f"Channel '{self.channel}' did not connect within "
                f"{timeout:.1f}s",
            ) from exc

    async def apply_host_config_async(
        self,
        channel_cfg,
        *,
        show_tool_details: bool | None = None,
    ) -> None:
        """Atomically update verified host-only fields under ingress lock."""
        if hasattr(channel_cfg, "model_dump"):
            data = channel_cfg.model_dump()
        elif isinstance(channel_cfg, dict):
            data = dict(channel_cfg)
        else:
            data = dict(vars(channel_cfg))
        async with self._ingress_lock:
            self.apply_host_config(
                data,
                show_tool_details=show_tool_details,
            )
            updated_config = dict(self._launch_spec.config)
            for key in HOST_ONLY_HOT_APPLY_FIELDS:
                if key in data:
                    updated_config[key] = data[key]
            self._launch_spec = replace(
                self._launch_spec,
                config=updated_config,
            )

    async def force_stop_transport(self) -> None:
        """Stop the worker transport to unblock shielded RPC calls on expiry."""
        self._ingress_open = False
        self.endpoint_service.fence()
        self._text_merge_stopping = True
        if self._admission_wakeup is not None:
            self._admission_wakeup()
        await self.channel_process.stop(timeout=2.0)

    async def stop(self):
        self.last_stop_result = None
        self._ingress_open = False
        self.endpoint_service.fence()
        self._text_merge_stopping = True
        if self._admission_wakeup is not None:
            self._admission_wakeup()
        return await run_async_to_completion(self._stop())

    @staticmethod
    def _stop_complete(result):
        return (
            result.exited
            and not result.residual
            and result.acknowledged is not False
        )

    async def _stop(self):
        async with self._lifecycle_lock:
            await self._stop_stream_flushes()
            self._pending_content_by_session.clear()
            self._upload_sizes.clear()
            self._buffered_handles.clear()
            self._buffered_ids.clear()
            self.private_replies.clear()
            # Cancel owned requests before retiring their process generation.
            for state in self._text_merge.values():
                if state.timer is not None:
                    state.timer.cancel()
                if state.flush is not None:
                    state.flush.cancel()
            for handle in tuple(self._text_merge):
                await self._cancel_response_text(handle)
            residual = ()
            if self.endpoint_service.forwarder is not None:
                residual = await self.endpoint_service.forwarder.drain(
                    self.endpoint_service,
                    timeout=self._launch_spec.shutdown_timeout,
                )
            unactivated_candidate = self.channel_process.activation_pending
            if unactivated_candidate:
                # Unactivated candidates must never overwrite persisted state
                # during teardown, even if a driver's stop() attempts writes.
                self._state_closed = True
            try:
                result = await self.channel_process.stop()
            finally:
                # Driver.stop may checkpoint until worker shutdown finishes.
                self._state_closed = True
            try:
                async with asyncio.timeout(self._launch_spec.shutdown_timeout):
                    async with self._state_lock:
                        pass
            except TimeoutError:
                residual = (*residual, "HOST_STATE_IO_PENDING")
            if residual:
                result = replace(
                    result,
                    residual=tuple(
                        dict.fromkeys((*result.residual, *residual)),
                    ),
                )
            self.last_stop_result = result
            stop_ok = (
                result.exited and not result.residual
                if unactivated_candidate
                else self._stop_complete(result)
            )
            if not stop_ok:
                raise RuntimeError("CHANNEL_STOP_INCOMPLETE")
            self._prepare_completed = False
            self._started = False
            return result

    def set_enqueue_async(self, callback):
        self._enqueue_async = callback
        if callback is None:
            self._ingress_open = False

    async def health_check(self):
        snapshot = self.channel_process.health_snapshot()
        return {
            "channel": self.channel,
            "status": (
                "healthy"
                if snapshot["state"] == "ready"
                and snapshot["platform_state"] == "connected"
                else "unhealthy"
            ),
            **snapshot,
            "error": snapshot["last_error"],
            "last_diagnostic": (
                f"AUTH_REQUIRED"
                if self.channel_process.auth_required
                else self._last_diagnostic
            ),
        }

    async def _diagnostic(self, params, notification):
        identity = self._identity().to_mapping()
        if not isinstance(params, dict) or set(params) != {
            *identity,
            "reason_code",
        }:
            raise ValueError("DIAGNOSTIC_INVALID")
        self._check_identity(
            IdentityParams.from_mapping(
                {key: params[key] for key in identity},
            ),
        )
        reason = params["reason_code"]
        if reason not in {
            "HOST_ADMISSION_EXHAUSTED",
            "RESPONSE_FINISH_FAILED",
            "RESPONSE_FINISH_UNKNOWN",
        }:
            raise ValueError("DIAGNOSTIC_INVALID")
        self._record_diagnostic(reason)

    async def _auth_required(self, params, notification):
        if isinstance(params, AuthRequiredParams):
            params = params.to_mapping()
        params = AuthRequiredParams.from_mapping(params)
        self._check_identity(params)
        snapshot = self.channel_process.health_snapshot()
        if (
            AUTH_QRCODE_CAPABILITY not in self.descriptor.capabilities
            or not self.enabled
            or not self._ingress_open
            or self._text_merge_stopping
            or snapshot["state"] != "ready"
            or snapshot["platform_state"] != "connecting"
        ):
            return
        self.channel_process.auth_required = True
        logger.info(
            f"{self.channel} login requires QR authorization "
            f"(scan URL redacted from logs)",
        )

    def _record_diagnostic(self, reason, *, request_id=None):
        detail = (
            f" rpc_result=unknown request_id={request_id}"
            if request_id is not None
            else f""
        )
        self._last_diagnostic = reason
        logger.warning(f"Channel diagnostic: {reason}{detail}")

    def _record_finish_failure(self, error):
        if _finish_result_unknown(error):
            self._last_diagnostic = f"RESPONSE_FINISH_UNKNOWN"
        else:
            self._record_diagnostic(f"RESPONSE_FINISH_FAILED")

    async def _event_batch(self, params, request):
        # RPC cancellation cannot split queue commit from the dedup record.
        return await run_async_to_completion(self._admit_batch(params))

    async def _admit_batch(self, params):
        batch = (
            params
            if isinstance(params, EventBatchParams)
            else EventBatchParams.from_mapping(params)
        )
        accepted, duplicates, rejected = [], [], list(batch.invalid_events)
        async with self._ingress_lock:
            for event in batch.events:
                try:
                    self._check_identity(event)
                except ValueError:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            "STALE_GENERATION",
                            False,
                        ),
                    )
                    continue
                if (
                    event.actor_unknown
                    and UNKNOWN_ACTOR_CAPABILITY
                    not in self.descriptor.capabilities
                ):
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            "CAPABILITY_REQUIRED",
                            False,
                        ),
                    )
                    continue
                if event.event_id in self._accepted:
                    duplicates.append(event.event_id)
                    continue
                decision_key = (batch.batch_id, event.event_id)
                denied = self._admission_denials.get(decision_key)
                if denied is not None:
                    rejected.append(denied)
                    continue
                try:
                    payload = self._normalize_event(event)
                except ProtocolValidationError:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            "SCHEMA_MISMATCH",
                            False,
                        ),
                    )
                    continue
                meta = payload["meta"]
                if not self._check_group_mention(
                    bool(meta.get("is_group")),
                    meta,
                ):
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            "MENTION_REQUIRED",
                            False,
                        ),
                    )
                    continue
                if self.channel_process.activation_pending:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            f"CHANNEL_NOT_ACTIVATED",
                            True,
                        ),
                    )
                    continue
                if not self._ingress_open:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            "CHANNEL_STOPPING",
                            True,
                        ),
                    )
                    continue
                if self._enqueue_async is None:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            "QUEUE_UNAVAILABLE",
                            True,
                        ),
                    )
                    continue
                # Reuse the host ACL store and denial reply before committing
                # admission. Consumption still rechecks changing ACL policy.
                # The same IPC batch retry must not repeat the denial effect;
                # a fresh platform push is a fresh admission decision.
                blocked = await BaseChannel.deny_unauthorized_input(
                    self,
                    payload,
                )
                try:
                    self._check_identity(event)
                except ValueError:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            "STALE_GENERATION",
                            False,
                        ),
                    )
                    continue
                if self.channel_process.activation_pending:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            f"CHANNEL_NOT_ACTIVATED",
                            True,
                        ),
                    )
                    continue
                if not self._ingress_open:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            "CHANNEL_STOPPING",
                            True,
                        ),
                    )
                    continue
                if blocked:
                    denial = RejectedEvent(
                        event.event_id,
                        "ACCESS_DENIED",
                        False,
                    )
                    self._admission_denials[decision_key] = denial
                    while len(self._admission_denials) > 4096:
                        self._admission_denials.popitem(last=False)
                    rejected.append(denial)
                    continue
                try:
                    result = await self._enqueue_async(payload)
                except Exception:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            "QUEUE_UNAVAILABLE",
                            True,
                        ),
                    )
                    continue
                if not result.accepted:
                    rejected.append(
                        RejectedEvent(
                            event.event_id,
                            result.reason_code,
                            result.retryable,
                        ),
                    )
                    continue
                self._accepted[event.event_id] = None
                while len(self._accepted) > 4096:
                    self._accepted.popitem(last=False)
                accepted.append(event.event_id)
        if logger.isEnabledFor(logging.DEBUG):
            reasons = sorted({item.reason_code for item in rejected})
            logger.debug(
                f"{self.channel} ingress batch "
                f"instance_id={self._launch_spec.instance_id} "
                f"generation={self._launch_spec.generation} "
                f"accepted={len(accepted)} duplicate={len(duplicates)} "
                f"rejected={len(rejected)} reasons={reasons}",
            )
        return EventBatchAck(
            tuple(accepted),
            tuple(duplicates),
            tuple(rejected),
            batch.batch_id,
        ).to_mapping()

    def _state_path(self):
        if self._workspace_dir is None:
            return None
        scope = hashlib.sha256(
            (self.channel + ":" + self._launch_spec.instance_id).encode(),
        ).hexdigest()
        return self._workspace_dir / "channel_state" / (scope + ".json")

    def _check_state_open(self, params, *, write: bool = False):
        self._check_identity(params)
        if self._state_closed:
            raise ValueError("CHANNEL_STOPPING")
        if write and self.channel_process.activation_pending:
            raise RpcError(
                RPC_LIFECYCLE_ERROR,
                f"Host state write rejected before activation",
                data={f"reason_code": f"STATE_WRITE_FORBIDDEN"},
            )

    async def _host_state(self, operation, params):
        params = (
            params
            if isinstance(params, HostStateParams)
            else HostStateParams.from_mapping(params)
        )
        write = operation in {f"put", f"delete"}
        self._check_state_open(params, write=write)
        async with self._state_lock:
            self._check_state_open(params, write=write)
            return await run_sync_io(
                self._state_operation,
                operation,
                params,
            )

    async def _host_receipt(self, operation, params):
        params = (
            params
            if isinstance(params, HostStateParams)
            else HostStateParams.from_mapping(params)
        )
        write = operation == f"put"
        self._check_state_open(params, write=write)
        if params.schema_version != 1 or operation not in {"get", "put"}:
            raise ValueError("RESPONSE_RECEIPT_VERSION")
        async with self._state_lock:
            self._check_state_open(params, write=write)
            return await run_sync_io(
                self._receipt_operation,
                operation,
                params,
            )

    def _receipt_operation(self, operation, params):
        from ...channel_protocol.response_receipts import ResponseReceiptStore

        path = self._state_path()
        if path is None:
            raise ValueError("WORKSPACE_IDENTITY_REQUIRED")
        store = ResponseReceiptStore(path.with_suffix(".receipts.sqlite3"))
        if operation == "get":
            return {"value": store.get(params.key)}
        store.put(params.key, params.value)
        return {"stored": True}

    def _state_operation(self, operation, params):
        path = self._state_path()
        if path is not None:
            try:
                with path.open("rb") as source:
                    raw = source.read(_STATE_MAX_BYTES + 1)
            except FileNotFoundError:
                self._state = {}
            else:
                if len(raw) > _STATE_MAX_BYTES:
                    raise ValueError("HOST_STATE_CAPACITY")
                restored = json.loads(raw)
                if (
                    not isinstance(restored, dict)
                    or len(restored) > _STATE_MAX_KEYS
                ):
                    raise ValueError("HOST_STATE_INVALID")
                if any(
                    not isinstance(row, dict)
                    or set(row) != {"schema_version", "value"}
                    or type(row["schema_version"]) is not int
                    or row["schema_version"] < 1
                    for row in restored.values()
                ):
                    raise ValueError("HOST_STATE_INVALID")
                self._state = restored
        key = params.key
        if operation == "get":
            row = self._state.get(key)
            if row and row["schema_version"] != params.schema_version:
                raise ValueError("HOST_STATE_VERSION")
            return {"value": row["value"] if row else None}
        updated = dict(self._state)
        if operation == "delete":
            updated.pop(key, None)
        else:
            updated[key] = {
                "schema_version": params.schema_version,
                "value": params.value,
            }
        raw = json.dumps(updated, ensure_ascii=False, allow_nan=False).encode()
        if len(updated) > _STATE_MAX_KEYS or len(raw) > _STATE_MAX_BYTES:
            raise ValueError("HOST_STATE_CAPACITY")
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=path.parent,
                    delete=False,
                ) as output:
                    temporary = Path(output.name)
                    output.write(raw)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        self._state = updated
        return {"stored": True}

    def _debounce_payload(self, payload):
        ready = super()._debounce_payload(payload)
        if isinstance(payload, dict):
            meta = payload.setdefault("meta", {})
        else:
            meta = getattr(payload, "channel_meta", None)
            if meta is None:
                meta = {}
                payload.channel_meta = meta
        session_id = self._message_debounce_key(payload)
        # Platform edits keep their message ID but have a new delivery ID.
        # Preserve both across media/caption joins and batch coalescing.
        buffered = (
            self._buffered_ids.pop(session_id, {})
            if ready
            else (self._buffered_ids.setdefault(session_id, {}))
        )
        for key in ("_sdk_event_ids", "_sdk_message_ids"):
            ids = buffered.setdefault(key, [])
            ids.extend(meta.get(key, ()))
            if ready:
                meta[key] = list(dict.fromkeys(ids))
        if ready:
            handles = self._buffered_handles.pop(session_id, [])
            if handles:
                meta["_merged_response_handles"] = list(
                    dict.fromkeys(
                        [
                            *handles,
                            *(meta.get("_merged_response_handles") or []),
                        ],
                    ),
                )
        else:
            handles = self._buffered_handles.setdefault(session_id, [])
            previous_count = len(handles)
            for handle in _response_handles(meta):
                if handle and handle not in handles:
                    handles.append(handle)
            if len(handles) > previous_count:
                now = time.monotonic()
                if now >= self._next_debounce_route_log:
                    waiting = sum(map(len, self._buffered_handles.values()))
                    if waiting >= _DEBOUNCE_ROUTE_LOG_THRESHOLD:
                        self._next_debounce_route_log = (
                            now + _DEBOUNCE_ROUTE_LOG_INTERVAL
                        )
                        logger.warning(
                            f"{self.channel} NO_TEXT_DEBOUNCE_BACKLOG: "
                            f"waiting_routes={waiting}",
                        )
        return ready

    async def _prepare_native_batch(self, items):
        if not items:
            return items
        key = self._message_debounce_key(items[0])
        fresh, retries, chat_id = await self._partition_session_items(
            items,
            self._buffered_ids.get(key, {}).get("_sdk_event_ids", ()),
        )
        if retries:
            retained = _retained_response_handles(
                self._workspace.sessions.active_payloads(chat_id),
            )
            retained.update(self._buffered_handles.get(key, ()))
            for item in fresh:
                retained.update(_response_handles(item["meta"]))
            handles = [
                handle
                for item in retries
                for handle in _response_handles(item["meta"])
            ]
            try:
                await self._finish_route(
                    {"_merged_response_handles": handles},
                    "cancelled",
                    retained,
                )
            except Exception as exc:
                self._record_finish_failure(exc)
        return fresh

    def merge_native_items(self, items):
        if not items:
            return None
        meta = dict(items[-1].get("meta") or {})
        meta["_merged_response_handles"] = list(
            dict.fromkeys(
                handle
                for item in items
                for handle in _response_handles(item.get("meta") or {})
            ),
        )
        for key in ("_sdk_event_ids", "_sdk_message_ids"):
            meta[key] = list(
                dict.fromkeys(
                    value
                    for item in items
                    for value in (item.get("meta") or {}).get(key, ())
                ),
            )
        meta["_sdk_acl_sender_id"] = items[0].get("acl_sender_id", "")
        return {
            **items[0],
            **items[-1],
            "acl_sender_id": items[0].get("acl_sender_id", ""),
            "content_parts": [
                part
                for item in items
                for part in item.get("content_parts", [])
            ],
            "meta": meta,
        }

    def build_agent_request_from_native(self, native_payload):
        meta = dict(native_payload.get("meta") or {})
        actor_unknown = native_payload.get("actor_unknown") is True
        if actor_unknown and (
            UNKNOWN_ACTOR_CAPABILITY not in self.descriptor.capabilities
            or any(
                value != ""
                for value in (
                    native_payload.get("sender_id"),
                    native_payload.get("acl_sender_id"),
                    native_payload.get("user_id"),
                    meta.get("user_id"),
                )
            )
        ):
            raise ProtocolValidationError("Invalid anonymous actor")
        user_id = (
            native_payload.get("user_id")
            or meta.get("user_id")
            or native_payload.get("sender_id", "")
        )
        query = self._extract_query_from_payload(native_payload)
        approval_command = False
        source_request_id = ""
        if query.lstrip().startswith("/"):
            from qwenpaw.runtime.commands.control import (
                _COMMAND_REGISTRY,
                _extract_command_token,
                ApprovalCommandHandler,
                ApproveCommandHandler,
                DenyCommandHandler,
            )

            if isinstance(
                _COMMAND_REGISTRY.get(_extract_command_token(query)),
                (
                    ApprovalCommandHandler,
                    ApproveCommandHandler,
                    DenyCommandHandler,
                ),
            ):
                approval_command = True
                user_id = str(
                    native_payload.get("acl_sender_id") or "",
                ).strip()
                if not user_id:
                    raise ValueError("APPROVAL_OPERATOR_UNAVAILABLE")
                from qwenpaw.runtime.commands.control import parse_args

                token = _extract_command_token(query)
                args = parse_args(query.lstrip(), token)
                source_request_id = args.get("request_id", "")
                if token.lower() in {"/approve", "/deny"}:
                    source_request_id = next(
                        (
                            part
                            for part in args.get("_raw_args", "").split()
                            if not part.startswith("--")
                        ),
                        "",
                    )
        request = self.build_agent_request_from_user_content(
            channel_id=self.channel,
            sender_id=user_id,
            session_id=native_payload.get("session_id")
            or self.resolve_session_id(user_id, meta),
            content_parts=native_payload.get("content_parts") or [],
            channel_meta=meta,
        )
        request.channel_meta = meta
        request._channel_actor_unknown = actor_unknown
        if approval_command:
            from qwenpaw._control_state import (
                ControlRequestBinding,
                ControlCommandState,
            )

            request.root_session_id = (
                meta.get("root_session_id") or request.session_id
            )
            handle = meta.get("response_handle")
            if handle:
                try:
                    request._channel_control_state = ControlCommandState(
                        ControlRequestBinding(
                            command_request_id=uuid.uuid4().hex,
                            **self._identity().to_mapping(),
                            response_handle=handle,
                            session_id=request.session_id,
                            root_session_id=request.root_session_id,
                            user_id=user_id,
                            agent_id=getattr(self._workspace, "agent_id", None)
                            or "default",
                            source_request_id=source_request_id,
                        ),
                    )
                except ValueError:
                    pass
        return request

    def resolve_session_id(self, sender_id, channel_meta=None):
        value = (channel_meta or {}).get("session_id")
        if value:
            return value
        return super().resolve_session_id(sender_id, channel_meta)

    def get_debounce_key(self, payload):
        if not isinstance(payload, dict):
            return super().get_debounce_key(payload)
        value = (payload.get("meta") or {}).get("debounce_key")
        if not isinstance(value, str) or not value.strip():
            raise ProtocolValidationError("Standard debounce_key required")
        return value

    def to_handle_from_target(self, *, user_id, session_id):
        return encode_reply_target(user_id=user_id, session_id=session_id)

    @staticmethod
    def _target_identity_str(value):
        """Normalize a target identity field to str, rejecting booleans."""
        if value is None or isinstance(value, bool):
            return f""
        return value if isinstance(value, str) else str(value)

    def get_to_handle_from_request(self, request):
        """Return a stable, replayable outbound target for the request."""
        user_id = self._target_identity_str(
            getattr(request, f"user_id", f""),
        )
        session_id = self._target_identity_str(
            getattr(request, f"session_id", f""),
        )
        if user_id or session_id:
            return self.to_handle_from_target(
                user_id=user_id,
                session_id=session_id,
            )
        meta = getattr(request, f"channel_meta", None) or {}
        return meta.get(f"response_handle") or f""

    def prepare_replay(self, to_handle, meta=None):
        """Prepare a replayable target handle and cleaned metadata.

        Drops ephemeral response handles and runtime state while preserving
        platform routing fields and enforcing the _reply_unknown fence.
        """
        to_handle, clean_meta = super().prepare_replay(to_handle, meta)
        response_handle = clean_meta.pop(f"response_handle", None)
        if meta and meta.get(f"_bot_prefix_from_config"):
            clean_meta.pop(f"bot_prefix", None)

        try:
            if decode_reply_target(to_handle) is not None:
                return to_handle, clean_meta
            native = to_handle.strip()
        except ProtocolValidationError:
            native = f""
        reply_prefixes = (
            (f"{self.channel}:reply:", f"sdk:reply:")
            if self.channel
            else (f"sdk:reply:",)
        )
        if (
            native
            and to_handle != response_handle
            and not native.startswith(reply_prefixes)
        ):
            return to_handle, clean_meta

        user_id = self._target_identity_str(clean_meta.get(f"user_id"))
        session_id = self._target_identity_str(clean_meta.get(f"session_id"))
        if not (user_id.strip() or session_id.strip()):
            raise ValueError(f"OUTBOUND_TARGET_UNKNOWN")
        target = self.to_handle_from_target(
            user_id=user_id,
            session_id=session_id,
        )
        return target, clean_meta

    def get_on_reply_sent_args(self, request, to_handle):
        return request.user_id, request.session_id

    def _require_enabled(self):
        if not self.enabled:
            raise _ChannelLifecycleError(
                OutboundResult(
                    "disabled",
                    DeliveryState.FAILED,
                    "CHANNEL_DISABLED",
                ),
            )

    async def _route(self, to_handle, meta):
        self._require_enabled()
        await self._wait_connected()
        if meta.get("response_handle"):
            return meta["response_handle"]
        try:
            result = await self.channel_process.call(
                "channel.response.open",
                {
                    **self._identity().to_mapping(),
                    "to_handle": to_handle,
                    # Local policy cache contains a DTO; route metadata is
                    # pure wire data. Keep the cache for unknown retry locally.
                    "meta": {
                        key: value
                        for key, value in meta.items()
                        if key not in {"_response_policy", "_text_merge_error"}
                    },
                },
            )
        except RpcError as exc:
            if exc.code == RPC_RESPONSE_OPEN_FAILED:
                raise _ResponseOpenDeliveryError(exc) from exc
            if _rpc_result_unknown(exc):
                meta["_reply_unknown"] = True
                raise ChannelDeliveryError(
                    OutboundResult(
                        "unroutable",
                        DeliveryState.UNKNOWN,
                        "PLATFORM_RESULT_UNKNOWN",
                    ),
                ) from exc
            if (
                isinstance(exc.data, dict)
                and exc.data.get("reason_code") == "OUTBOUND_TARGET_UNKNOWN"
            ):
                raise ChannelDeliveryError(
                    OutboundResult(
                        "unroutable",
                        DeliveryState.FAILED,
                        "OUTBOUND_TARGET_UNKNOWN",
                    ),
                ) from exc
            raise
        meta["response_handle"] = result["response_handle"]
        return result["response_handle"]

    async def _send_operation(
        self,
        to_handle,
        meta,
        operation,
        *,
        _format_entry=None,
        **fields,
    ):
        self._require_enabled()
        meta = meta if meta is not None else {}
        if self._response_context.get() is None and not meta.get(
            "response_handle",
        ):
            try:
                async with self._response_scope(meta):
                    return await self._send_operation_owned(
                        to_handle,
                        meta,
                        operation,
                        _format_entry=_format_entry,
                        **fields,
                    )
            finally:
                # _response_scope already finished this ephemeral route; drop
                # it and its non-serializable policy cache unless delivery is
                # unknown.
                if not meta.get(f"_reply_unknown"):
                    meta.pop(f"response_handle", None)
                    meta.pop(f"_response_policy", None)
        return await self._send_operation_owned(
            to_handle,
            meta,
            operation,
            _format_entry=_format_entry,
            **fields,
        )

    def _with_bot_prefix(self, send_meta):
        result = super()._with_bot_prefix(send_meta)
        if result is not send_meta:
            result["_bot_prefix_from_config"] = True
        return result

    def _reply_prefixes(self, meta, policy):
        metadata_prefix = meta.get("bot_prefix")
        if policy.configured_prefix:
            return metadata_prefix, self.bot_prefix
        return (
            "" if meta.get("_bot_prefix_from_config") else metadata_prefix
        ), ""

    def _format_send_fields(
        self,
        fields,
        meta,
        policy,
        entry,
        *,
        strip_text=False,
    ):
        metadata_prefix, configured_prefix = self._reply_prefixes(meta, policy)
        if entry == "direct":
            prefix = (
                (metadata_prefix or configured_prefix)
                if policy.direct_prefix
                else ""
            )
            separator = ""
        else:
            prefix = (
                metadata_prefix if policy.parts_metadata_prefix else ""
            ) or (configured_prefix if policy.parts_configured_prefix else "")
            separator = "  "
        prefixed = []
        for part in fields["content_parts"]:
            if strip_text and part.get("type") == "text":
                part = {**part, "text": part["text"].strip()}
            if (
                prefix
                and part.get("type") == "text"
                and (not strip_text or part["text"])
            ):
                part = {**part, "text": prefix + separator + part["text"]}
                if entry == "parts" and policy.parts_preserve_order:
                    prefix = ""
            prefixed.append(part)
        return {**fields, "content_parts": prefixed}

    async def _send_operation_owned(
        self,
        to_handle,
        meta,
        operation,
        *,
        _format_entry=None,
        **fields,
    ):
        self._require_enabled()
        scope = self._response_context.get()
        if scope is not None:
            scope["meta"] = meta
        try:
            route = await self._route(to_handle, meta)
        except _ResponseOpenDeliveryError as exc:
            raise ChannelDeliveryError(exc.result) from exc
        deferred_format = None
        if _format_entry is not None:
            response_policy = await self._response_policy(to_handle, meta)
            policy = response_policy.send_format or SendFormatPolicy()
            if (
                TEXT_MERGE_CAPABILITY in self.descriptor.capabilities
                and response_policy.text_merge_delay_ms is not None
                and response_policy.text_merge_format_on_flush
                and _format_entry == "parts"
                and operation == "message.create"
                and fields.get("content_source") not in {"event", "structured"}
                and fields.get("approval") is None
                and fields.get("approval_resolution") is None
                and fields.get("content_parts")
                and all(
                    part.get("type") == "text"
                    for part in fields["content_parts"]
                )
            ):
                deferred_format = policy
            else:
                fields = self._format_send_fields(
                    fields,
                    meta,
                    policy,
                    _format_entry,
                )
        if TEXT_MERGE_CAPABILITY in self.descriptor.capabilities:
            policy = await self._response_policy(to_handle, meta)
            if policy.text_merge_delay_ms is not None:
                parts = fields.get("content_parts")
                mergeable = (
                    operation == "message.create"
                    and fields.get("content_source")
                    not in {"event", "structured"}
                    and fields.get("approval") is None
                    and fields.get("approval_resolution") is None
                    and parts
                )
                if mergeable and all(
                    part.get("type") == "text" for part in parts
                ):
                    await self._buffer_response_text(
                        to_handle,
                        meta,
                        fields,
                        separator_newlines=(
                            policy.text_merge_separator_newlines
                        ),
                        format_policy=deferred_format,
                    )
                    return None
                independent_media = (
                    mergeable
                    and not policy.text_merge_flush_before_media
                    and not (
                        policy.send_format
                        and policy.send_format.parts_preserve_order
                    )
                    and all(
                        part.get("type") in {"image", "video", "file", "audio"}
                        for part in parts
                    )
                )
                if not independent_media:
                    await self._flush_response_text(
                        route,
                        meta=meta,
                        clear_determinate=True,
                    )
        return await self._send_operation_immediate(
            to_handle,
            meta,
            operation,
            **fields,
        )

    @staticmethod
    def _visible_fields(operation, fields, binding):
        if not binding or not binding.superseded:
            return fields
        if operation == "stream.end":
            # Start publishes a placeholder at sequence 0. Close it visibly
            # only if no preview could have reached the driver.
            terminal = "⏹" if fields.get("sequence") == 1 else ""
            return {**fields, "accumulated_text": terminal}
        if operation in {"stream.start", "stream.delta"}:
            return None
        if operation != "message.create" or (
            fields.get("approval") or fields.get("approval_resolution")
        ):
            return fields
        # Media and projected tool facts keep their original route and order.
        parts = [
            part
            for part in fields.get("content_parts", ())
            if part["type"] not in {"text", "refusal"}
        ]
        if not parts:
            return None
        retained = {**fields, "content_parts": parts}
        retained.pop("raw_completed_text_sources", None)
        return retained

    async def _send_operation_immediate(
        self,
        to_handle,
        meta,
        operation,
        _stream_event=None,
        **fields,
    ):
        binding = (
            ReplyText.for_event(_stream_event)
            if _stream_event is not None
            else native_reply_text.get()
        )
        fields = self._visible_fields(operation, fields, binding)
        if fields is None:
            return None
        route = meta["response_handle"]
        fingerprint = hashlib.sha256(
            json.dumps([route, operation, fields], sort_keys=True).encode(),
        ).hexdigest()
        pending = meta.get("_pending_delivery")
        if meta.get("_reply_unknown") and (
            not pending or pending["fingerprint"] != fingerprint
        ):
            raise ChannelDeliveryError(
                OutboundResult(
                    "unsettled",
                    DeliveryState.UNKNOWN,
                    "PLATFORM_RESULT_UNKNOWN",
                ),
            )
        delivery_id = (
            pending["delivery_id"]
            if pending and pending["fingerprint"] == fingerprint
            else uuid.uuid4().hex
        )
        self._require_enabled()
        parts = fields.get("content_parts", [])
        try:
            await update_outbound_media(
                self._workspace_dir,
                parts,
                delivery_id,
                pending=True,
            )
        except BaseException:
            # This attempt has not reached IPC. Pins from an earlier unknown
            # delivery with the same identifier still belong to that attempt.
            if not pending or pending["delivery_id"] != delivery_id:
                await run_async_to_completion(
                    update_outbound_media(
                        self._workspace_dir,
                        parts,
                        delivery_id,
                        pending=False,
                    ),
                )
            raise
        # Pinning local outbound media can yield. Recheck at RPC submission.
        visible = self._visible_fields(operation, fields, binding)
        if visible != fields:
            if meta.get("_reply_unknown"):
                raise ChannelDeliveryError(
                    OutboundResult(
                        "unsettled",
                        DeliveryState.UNKNOWN,
                        "PLATFORM_RESULT_UNKNOWN",
                    ),
                )
            await update_outbound_media(
                self._workspace_dir,
                fields.get("content_parts", []),
                delivery_id,
                pending=False,
            )
            if visible is None:
                return None
            return await self._send_operation_immediate(
                to_handle,
                meta,
                operation,
                _stream_event,
                **visible,
            )
        meta["_pending_delivery"] = {
            "delivery_id": delivery_id,
            "fingerprint": fingerprint,
        }
        if "approval_resolution" in fields:
            meta["_pending_delivery"]["payload"] = {
                "to_handle": route,
                "operation": operation,
                **fields,
            }
        try:
            result = OutboundResult.from_mapping(
                await self.channel_process.call(
                    "channel.send",
                    {
                        **self._identity().to_mapping(),
                        "delivery_id": delivery_id,
                        "to_handle": route,
                        "operation": operation,
                        **fields,
                    },
                ),
            )
            if result.state.value != "acknowledged":
                error = ChannelDeliveryError(result)
                if error.side_effect_possible:
                    meta["_reply_unknown"] = True
                else:
                    meta.pop("_pending_delivery", None)
                    await update_outbound_media(
                        self._workspace_dir,
                        fields.get("content_parts", []),
                        delivery_id,
                        pending=False,
                    )
                raise error
        except (ChannelCallUnknown, asyncio.CancelledError):
            meta["_reply_unknown"] = True
            raise
        except RpcError as exc:
            if _rpc_result_unknown(exc):
                meta["_reply_unknown"] = True
            raise
        meta.pop("_pending_delivery", None)
        meta["_last_delivery_id"] = delivery_id
        if (
            operation in {"approval.card", "approval.resolution"}
            or operation in {"message.create", "message.update"}
            and (
                self._has_content_parts(fields.get("content_parts"))
                or str(fields.get("text") or "").strip()
            )
            or operation in {"stream.delta", "stream.end"}
            and str(fields.get("accumulated_text") or "").strip()
        ):
            self._record_reply_delivered(None, meta)
        await update_outbound_media(
            self._workspace_dir,
            fields.get("content_parts", []),
            delivery_id,
            pending=False,
        )
        return delivery_id

    def _is_isolated_reply_scope(self):
        scope = self._response_context.get()
        return bool(scope and scope.get(f"isolate_delivery_errors"))

    def _is_clearable_text_merge_error(self, state):
        error = state.error
        return (
            self._is_isolated_reply_scope()
            and isinstance(error, ChannelDeliveryError)
            and not isinstance(error, _ChannelLifecycleError)
            and error.state == f"failed"
            and not error.side_effect_possible
            and not state.closed
            and state.fields is None
            and state.size == 0
            and state.flush is None
            and state.identity == self._identity().to_mapping()
        )

    @staticmethod
    def _is_unknown_delivery_error(exc, targets=()):
        if isinstance(exc, ChannelDeliveryError) and exc.side_effect_possible:
            return True
        if isinstance(exc, ChannelCallUnknown):
            return True
        if isinstance(exc, RpcError) and _rpc_result_unknown(exc):
            return True
        return any(target.get(f"_reply_unknown") for target in targets)

    def _delivery_meta_targets(self, request, send_meta):
        targets = super()._delivery_meta_targets(request, send_meta)
        scope = self._response_context.get()
        if scope is not None:
            for item in (scope.get(f"meta"), scope):
                if isinstance(item, dict) and all(
                    item is not t for t in targets
                ):
                    targets.append(item)
        return targets

    def _mark_hook_delivery(self, request, send_meta, has_content):
        # IsolatedChannelProxy marks delivery only at confirmed driver handoff.
        return None

    def _record_reply_delivered(self, request, send_meta):
        if self._is_isolated_reply_scope():
            self._mark_reply_delivered(request, send_meta)

    async def _finalize_reply_delivery(self, request, send_meta):
        handles = list(
            dict.fromkeys(
                h
                for t in self._delivery_meta_targets(request, send_meta)
                for h in (
                    *t.get(f"_merged_response_handles", ()),
                    t.get(f"response_handle"),
                )
                if h
            ),
        )
        for handle in handles:
            await self._run_delivery_hook(
                request,
                send_meta,
                f"response_flush",
                self._flush_response_text(handle),
            )

    def _record_delivery_failure(self, request, send_meta, stage, exc):
        targets = self._delivery_meta_targets(request, send_meta)
        unknown = self._is_unknown_delivery_error(exc, targets)
        if unknown:
            for target in targets:
                target[f"_reply_unknown"] = True
        self._record_diagnostic(
            f"EVENT_DELIVERY_UNKNOWN" if unknown else f"EVENT_DELIVERY_FAILED",
        )
        handle = next(
            (
                t.get(f"response_handle")
                for t in targets
                if t.get(f"response_handle")
            ),
            None,
        )
        if handle:
            merge_state = self._text_merge.get(handle)
            if (
                merge_state is not None
                and merge_state.error is exc
                and self._is_clearable_text_merge_error(merge_state)
            ):
                merge_state.cleared_error = merge_state.error
                merge_state.error = None

    def _clear_locked_text_merge_error(self, state, meta, expected_exc=None):
        error = state.error
        if error is None:
            return (
                expected_exc is not None
                and self._is_isolated_reply_scope()
                and state.cleared_error is expected_exc
            )
        if expected_exc is not None and error is not expected_exc:
            return False
        if not self._is_clearable_text_merge_error(state):
            return False
        state.cleared_error = error
        state.error = None
        self._handle_delivery_error(
            None,
            meta,
            f"text_merge_flush",
            error,
        )
        return True

    async def _try_clear_text_merge_error(self, state, meta, exc):
        async with state.lock:
            return self._clear_locked_text_merge_error(
                state,
                meta,
                expected_exc=exc,
            )

    def _check_text_state(self, state):
        if state.error is not None:
            raise state.error
        if (
            state.closed
            or self._text_merge_stopping
            or state.identity != self._identity().to_mapping()
        ):
            raise ValueError("STALE_GENERATION")

    async def _buffer_response_text(
        self,
        to_handle,
        meta,
        fields,
        *,
        separator_newlines=1,
        format_policy=None,
    ):
        handle = meta["response_handle"]
        if meta.get("_reply_unknown"):
            raise ChannelDeliveryError(
                OutboundResult(
                    "unsettled",
                    DeliveryState.UNKNOWN,
                    "PLATFORM_RESULT_UNKNOWN",
                ),
            )
        if meta.get("_text_merge_error") is not None:
            raise meta["_text_merge_error"]
        if self._text_merge_stopping:
            raise ValueError("STALE_GENERATION")
        state = self._text_merge.get(handle)
        if state is None:
            if len(self._text_merge) >= _TEXT_MERGE_MAX_RESPONSES:
                error = ValueError("TEXT_MERGE_CAPACITY")
                meta["_text_merge_error"] = error
                raise error
            state = _ResponseText(
                to_handle,
                meta,
                self._identity().to_mapping(),
            )
            self._text_merge[handle] = state
        attributes = {
            k: deepcopy(v) for k, v in fields.items() if k != "content_parts"
        }
        text = "\n".join(p["text"] for p in fields["content_parts"])
        separator = "\n" * separator_newlines
        while True:
            async with state.lock:
                self._clear_locked_text_merge_error(state, meta)
                self._check_text_state(state)
                task = state.flush
                if task is None:
                    if state.fields is not None and (
                        state.fields != attributes
                        or state.format_policy != format_policy
                        or state.separator != separator
                    ):
                        task = self._begin_text_flush(handle, state)
                    else:
                        # Each fragment keeps its owner when Markdown replies
                        # combine tool notices and several candidate answers.
                        fragments = [
                            (owner, part)
                            for owner, part in state.fragments
                            if owner is None or not owner.superseded
                        ]
                        owner = native_reply_text.get()
                        if owner is not None and owner.superseded:
                            return
                        if fragments and fragments[-1][0] == owner:
                            fragments[-1] = (
                                owner,
                                fragments[-1][1] + separator + text,
                            )
                        else:
                            fragments.append((owner, text))
                        raw_text = separator.join(
                            part for _, part in fragments
                        )
                        candidate = self._merged_text_fields(
                            attributes,
                            raw_text,
                            meta,
                            format_policy,
                        )
                        size = len(
                            json.dumps(
                                {
                                    **state.identity,
                                    "delivery_id": "0" * 32,
                                    "to_handle": handle,
                                    "operation": "message.create",
                                    **candidate,
                                },
                                ensure_ascii=False,
                                allow_nan=False,
                                separators=(",", ":"),
                            ).encode("utf-8"),
                        )
                        if format_policy is not None:
                            size += len(raw_text.encode("utf-8"))
                        if (
                            self._text_merge_bytes - state.size + size
                            > _TEXT_MERGE_MAX_BYTES
                        ):
                            state.error = ValueError("TEXT_MERGE_CAPACITY")
                            meta["_text_merge_error"] = state.error
                            raise state.error
                        self._text_merge_bytes += size - state.size
                        state.fields, state.size = attributes, size
                        state.fragments = fragments
                        state.separator = separator
                        state.format_policy = format_policy
                        if state.timer is not None:
                            state.timer.cancel()
                            await self._await_text_task(state.timer)
                            state.timer = None
                        cached = meta.get("_response_policy")
                        delay = cached[1].text_merge_delay_ms if cached else 0
                        if delay:
                            state.timer = asyncio.create_task(
                                self._text_timer(handle, state, delay / 1000),
                                name="channel-text-merge",
                            )
                        return
            try:
                await asyncio.shield(task)
            except Exception as exc:
                if await self._try_clear_text_merge_error(state, meta, exc):
                    continue
                raise

    async def _text_timer(self, handle, state, delay):
        try:
            await asyncio.sleep(delay)
            await self._flush_response_text(handle)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Timer errors are rethrown by the next send/finish, never lost,
            # unless an isolated reply already observed and cleared this error.
            async with state.lock:
                if state.error is None and state.cleared_error is not exc:
                    state.error = exc

    def _begin_text_flush(self, handle, state):
        if state.flush is None:
            state.flush = asyncio.create_task(
                self._send_text_batch(handle, state),
                name="channel-text-flush",
            )
        return state.flush

    def _merged_text_fields(self, attributes, text, meta, policy):
        fields = {
            **attributes,
            "content_parts": [{"type": "text", "text": text}],
        }
        if policy is None:
            return fields
        return self._format_send_fields(
            fields,
            meta,
            policy,
            "parts",
            strip_text=policy.parts_strip_text,
        )

    async def _send_text_batch(self, handle, state):
        # A timer, a later send, or route cleanup can trigger the same flush.
        # Only the captured fragments determine which text may leave the host.
        token = native_reply_text.set(None)
        try:
            self._check_text_state(state)
            parts = [
                text
                for owner, text in state.fragments
                if owner is None or not owner.superseded
            ]
            if parts:
                fields = self._merged_text_fields(
                    state.fields,
                    state.separator.join(parts),
                    state.meta,
                    state.format_policy,
                )
                if (
                    state.format_policy is None
                    or fields["content_parts"][0]["text"]
                ):
                    await self._send_operation_immediate(
                        state.to_handle,
                        state.meta,
                        "message.create",
                        **fields,
                    )
        except BaseException as exc:
            state.error = (
                ChannelDeliveryError(
                    OutboundResult(
                        "unsettled",
                        DeliveryState.UNKNOWN,
                        "PLATFORM_RESULT_UNKNOWN",
                    ),
                )
                if isinstance(exc, asyncio.CancelledError)
                else exc
            )
            if (
                isinstance(exc, ChannelDeliveryError)
                and not exc.side_effect_possible
            ):
                self._text_merge_bytes -= state.size
                state.fields, state.size = None, 0
                state.fragments.clear()
            raise
        else:
            self._text_merge_bytes -= state.size
            state.fields, state.size = None, 0
            state.fragments.clear()
        finally:
            native_reply_text.reset(token)
            state.flush = None

    async def _flush_response_text(
        self,
        response_handle,
        *,
        meta=None,
        clear_determinate=False,
    ):
        state = self._text_merge.get(response_handle)
        if state is None:
            return
        error_meta = meta if isinstance(meta, dict) else state.meta
        async with state.lock:
            if clear_determinate:
                self._clear_locked_text_merge_error(state, error_meta)
            self._check_text_state(state)
            if state.timer is not None:
                timer, state.timer = state.timer, None
                if timer is not asyncio.current_task():
                    timer.cancel()
                    await self._await_text_task(timer)
            task = state.flush
            if task is None and state.fields is not None:
                task = self._begin_text_flush(response_handle, state)
        if task is not None:
            try:
                await asyncio.shield(task)
            except Exception as exc:
                if (
                    clear_determinate
                    and await self._try_clear_text_merge_error(
                        state,
                        error_meta,
                        exc,
                    )
                ):
                    return
                raise

    @staticmethod
    async def _await_text_task(task):
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled() or asyncio.current_task().cancelling():
                raise

    async def _cancel_response_text(self, response_handle):
        state = self._text_merge.get(response_handle)
        if state is None:
            return
        async with state.lock:
            state.closed = True
            if state.timer is not None:
                state.timer.cancel()
                await self._await_text_task(state.timer)
                state.timer = None
            task = state.flush
        if task is not None:
            try:
                await self._await_text_task(task)
            except Exception as exc:
                if state.error is not exc:
                    raise
        # Only settled work releases capacity, including an explicitly
        # cancelled unknown batch. The child journal still owns its receipt.
        async with state.lock:
            if self._text_merge.get(response_handle) is state:
                self._text_merge_bytes -= state.size
                state.size = 0
                state.fragments.clear()
                self._text_merge.pop(response_handle)

    def _log_text_merge_finish_skipped(self, error):
        if isinstance(error, ChannelDeliveryError):
            reason = (
                f"PLATFORM_RESULT_UNKNOWN"
                if error.side_effect_possible
                else f"PLATFORM_SEND_FAILED"
            )
        elif isinstance(error, ChannelCallUnknown) or (
            isinstance(error, RpcError) and _rpc_result_unknown(error)
        ):
            reason = f"PLATFORM_RESULT_UNKNOWN"
        elif isinstance(error, ValueError) and error.args in (
            (f"TEXT_MERGE_CAPACITY",),
            (f"STALE_GENERATION",),
        ):
            (reason,) = error.args
        else:
            reason = f"TEXT_MERGE_FAILED"
        logger.warning(
            f"{self.channel} RESPONSE_FINISH_SKIPPED: "
            f"stage=text_merge finish_sent=false reason={reason}",
        )

    async def _finish_route(self, meta, outcome, retained=()):
        if (
            outcome != "cancelled"
            and meta.get("_text_merge_error") is not None
        ):
            self._log_text_merge_finish_skipped(meta["_text_merge_error"])
            raise meta["_text_merge_error"]
        failure = None
        identity = self._identity()
        for handle in dict.fromkeys(_response_handles(meta)):
            if self._identity() != identity:
                break
            if handle in retained:
                continue
            checking_text_merge = outcome != f"cancelled"
            try:
                if outcome == "cancelled":
                    await self._cancel_response_text(handle)
                else:
                    try:
                        await self._flush_response_text(handle)
                    except ChannelDeliveryError as exc:
                        state = self._text_merge.get(handle)
                        if not (
                            outcome == "failed"
                            and exc.state == "failed"
                            and not exc.side_effect_possible
                            and state is not None
                            and state.error is exc
                            and state.fields is None
                            and state.size == 0
                            and state.flush is None
                            and state.identity == self._identity().to_mapping()
                        ):
                            raise
                        # The caller still receives the original send error.
                        # This exact batch has settled without an effect, so
                        # failed finish must release its child route/typing.
                if self._identity() != identity:
                    break
                checking_text_merge = False
                await self.channel_process.call(
                    "channel.response.finish",
                    {
                        **identity.to_mapping(),
                        "response_handle": handle,
                        "outcome": outcome,
                    },
                    # Cancellation closeout retains its control allowance;
                    # ordinary finish may perform a full native cleanup.
                    **({"timeout": 5.0} if outcome == "cancelled" else {}),
                )
                if self._identity() == identity:
                    await self._cancel_response_text(handle)
            except Exception as exc:
                if checking_text_merge:
                    self._log_text_merge_finish_skipped(exc)
                elif _finish_result_unknown(exc):
                    self._record_diagnostic(
                        f"RESPONSE_FINISH_UNKNOWN",
                        request_id=exc.request_id,
                    )
                failure = exc
        if failure is not None:
            raise failure

    async def send(self, to_handle, text, meta=None):
        meta = meta if meta is not None else {}
        await self._send_operation(
            to_handle,
            meta,
            "message.create",
            _format_entry="direct",
            **self._content_source_fields("direct"),
            content_parts=[{"type": "text", "text": text}],
        )

    def _content_source_fields(self, source):
        if CONTENT_SOURCE_CAPABILITY in self.descriptor.capabilities:
            return {"content_source": source}
        return {}

    async def send_media(self, to_handle, part, meta=None):
        self._require_enabled()
        value = (
            dict(part)
            if isinstance(part, dict)
            else part.model_dump(mode="json", exclude_none=True)
        )
        if value.get("type") not in {"image", "video", "file", "audio"}:
            raise ProtocolValidationError("Media part required")
        locator = (
            "data" if value["type"] == "audio" else value["type"] + "_url"
        )
        value = validate_content_part(
            {
                key: value[key]
                for key in ("type", locator, "filename", "mime_type", "format")
                if key in value
            },
        )
        await self._send_operation(
            to_handle,
            meta if meta is not None else {},
            "message.create",
            content_parts=[value],
            **self._content_source_fields("media"),
        )

    async def send_content_parts(self, to_handle, parts, meta=None):
        self._require_enabled()
        meta = meta if meta is not None else {}
        normalized = []
        for part in parts:
            value = (
                dict(part)
                if isinstance(part, dict)
                else part.model_dump(mode="json", exclude_none=True)
            )
            kind = value.get("type")
            if kind in {"text", "refusal"}:
                if body := value.get("text") or value.get("refusal"):
                    normalized.append({"type": "text", "text": body})
            elif kind in {"image", "file", "audio", "video"}:
                locator = "data" if kind == "audio" else kind + "_url"
                normalized.append(
                    {
                        key: value[key]
                        for key in (
                            "type",
                            locator,
                            "filename",
                            "mime_type",
                            "format",
                        )
                        if key in value
                    },
                )
        if not normalized:
            return None
        if self._response_context.get() is None and not meta.get(
            "response_handle",
        ):
            try:
                async with self._response_scope(meta):
                    return await self._send_parts_owned(
                        to_handle,
                        normalized,
                        meta,
                    )
            finally:
                # _response_scope already finished this ephemeral route; drop
                # it and its non-serializable policy cache unless delivery is
                # unknown.
                if not meta.get(f"_reply_unknown"):
                    meta.pop(f"response_handle", None)
                    meta.pop(f"_response_policy", None)
        return await self._send_parts_owned(to_handle, normalized, meta)

    async def _send_parts_owned(self, to_handle, parts, meta):
        try:
            response_policy = await self._response_policy(to_handle, meta)
        except _ResponseOpenDeliveryError as exc:
            raise ChannelDeliveryError(exc.result) from exc
        policy = response_policy.send_format or SendFormatPolicy()
        if policy.parts_preserve_order:
            outgoing = self._ordered_content_parts(
                parts,
                policy.parts_strip_text,
            )
            if not outgoing:
                return None
            # A mixed operation reaches the existing media boundary, which
            # flushes prior buffered text before dispatching this exact order.
            return await self._send_operation(
                to_handle,
                meta,
                "message.create",
                _format_entry="parts",
                **self._content_source_fields("content_parts"),
                content_parts=outgoing,
            )
        body = "\n".join(p["text"] for p in parts if p["type"] == "text")
        media = [p for p in parts if p["type"] != "text"]
        if policy.parts_strip_text and not (
            response_policy.text_merge_delay_ms is not None
            and response_policy.text_merge_format_on_flush
        ):
            body = body.strip()
        if response_policy.text_merge_delay_ms is not None and body and media:
            await self._send_operation(
                to_handle,
                meta,
                "message.create",
                _format_entry="parts",
                **self._content_source_fields("content_parts"),
                content_parts=[{"type": "text", "text": body}],
            )
            # The route policy chooses whether media flushes buffered text.
            body = ""
        outgoing = ([{"type": "text", "text": body}] if body else []) + media
        if not outgoing:
            return None
        result = await self._send_operation(
            to_handle,
            meta,
            "message.create",
            _format_entry="parts",
            **self._content_source_fields("content_parts"),
            content_parts=outgoing,
        )
        return result

    @staticmethod
    def _ordered_content_parts(parts, strip_text):
        outgoing, texts = [], []

        def flush_text():
            body = "\n".join(texts)
            texts.clear()
            if strip_text:
                body = body.strip()
            if body:
                outgoing.append({"type": "text", "text": body})

        for part in parts:
            if part["type"] == "text":
                texts.append(part["text"])
            else:
                flush_text()
                outgoing.append(part)
        flush_text()
        return outgoing

    async def deny_unauthorized_input(self, payload):
        identity = self._identity()
        blocked = await super().deny_unauthorized_input(payload)
        if blocked and self._identity() == identity:
            meta = (
                payload.get("meta", {})
                if isinstance(payload, dict)
                else getattr(payload, "channel_meta", {})
            )
            await self._finish_route(meta, "completed")
        return blocked

    async def _on_consume_error(self, request, to_handle, err_text):
        scope = self._response_context.get()
        meta = (
            scope["meta"]
            if scope is not None
            else getattr(request, "channel_meta", None) or {}
        )
        request.channel_meta = meta
        meta["_reply_failed"] = True
        await self._flush_response_text(
            meta.get(f"response_handle"),
            meta=meta,
            clear_determinate=True,
        )
        if not meta.get("_reply_unknown"):
            await super()._on_consume_error(request, to_handle, err_text)
            await self._flush_response_text(meta.get("response_handle"))

    async def _response_policy(self, to_handle, meta):
        route = await self._route(to_handle, meta)
        cached = meta.get("_response_policy")
        # A serialized copy (e.g. round-tripped through JSON for a runtime
        # tool) is not a policy; only reuse a live route/DTO pair.
        if (
            isinstance(cached, tuple)
            and len(cached) == 2
            and cached[0] == route
            and isinstance(cached[1], ResponsePolicy)
        ):
            return cached[1]
        try:
            value = await self.channel_process.call(
                f"channel.response.describe",
                {
                    **self._identity().to_mapping(),
                    f"response_handle": route,
                },
            )
        except RpcError as exc:
            reason_code = (
                exc.data.get(f"reason_code")
                if isinstance(exc.data, dict)
                else None
            )
            if reason_code in {
                f"RESPONSE_CLOSED",
                f"RESPONSE_HANDLE_UNKNOWN",
            }:
                raise ChannelDeliveryError(
                    OutboundResult(
                        f"unroutable",
                        DeliveryState.FAILED,
                        reason_code,
                        retryable=False,
                    ),
                ) from exc
            raise
        capabilities = self.descriptor.capabilities
        if (
            isinstance(value, dict)
            and set(value)
            & {
                "text_merge_delay_ms",
                "text_merge_flush_before_media",
                "text_merge_separator_newlines",
                "text_merge_format_on_flush",
            }
            and TEXT_MERGE_CAPABILITY not in capabilities
        ):
            raise ProtocolValidationError(
                "Text merge capability was not declared",
                reason_code="CAPABILITY_REQUIRED",
            )
        policy = ResponsePolicy.from_mapping(value)
        if (
            "raw_completed_text" in value
            and RAW_COMPLETED_TEXT_CAPABILITY not in capabilities
        ):
            raise ProtocolValidationError(
                "Raw completed text capability was not declared",
                reason_code="CAPABILITY_REQUIRED",
            )
        if (
            policy.content_source == "semantic"
            and STRUCTURED_PARTS_CAPABILITY not in capabilities
        ):
            raise ProtocolValidationError(
                "Structured content capability was not declared",
                reason_code="CAPABILITY_REQUIRED",
            )
        policy = ResponsePolicy(
            content_source=policy.content_source,
            streaming=policy.streaming
            and "streaming" in capabilities
            and self.streaming_enabled,
            prepare=policy.prepare and "response.prepare" in capabilities,
            completion_reaction=policy.completion_reaction
            and "reaction" in capabilities,
            send_format=policy.send_format,
            text_merge_delay_ms=policy.text_merge_delay_ms,
            continue_on_delivery_error=policy.continue_on_delivery_error,
            raw_completed_text=policy.raw_completed_text,
            text_merge_flush_before_media=policy.text_merge_flush_before_media,
            text_merge_separator_newlines=policy.text_merge_separator_newlines,
            text_merge_format_on_flush=policy.text_merge_format_on_flush,
        )
        meta["_response_policy"] = (route, policy)
        return policy

    async def _before_consume_process(self, request):
        self._require_enabled()
        scope = self._response_context.get()
        meta = getattr(request, "channel_meta", None) or {}
        request.channel_meta = meta
        if scope is not None:
            scope["meta"] = meta
        if meta.get("_reply_unknown"):
            raise ChannelDeliveryError(
                OutboundResult(
                    "unsettled",
                    DeliveryState.UNKNOWN,
                    "PLATFORM_RESULT_UNKNOWN",
                ),
            )
        policy = await self._response_policy(
            self.get_to_handle_from_request(request),
            meta,
        )
        if RUN_EVENTS_CAPABILITY in self.descriptor.capabilities:
            meta["_sdk_cycle"] = {
                "response_handle": meta["response_handle"],
                "run_id": run.run_id
                if (run := current_run.get())
                else uuid.uuid4().hex,
                "session_id": request.session_id,
                "user_id": request.user_id,
                "message_ids": list(meta.get("_sdk_message_ids", ())),
                "sender_id": meta.get("_sdk_sender_id", request.user_id),
                "acl_sender_id": meta.get(
                    "_sdk_acl_sender_id",
                    request.user_id,
                ),
            }
            if scope is not None:
                scope["run"] = meta["_sdk_cycle"]
            await self._notify_run(meta, "start", "running")
        if not policy.prepare:
            return
        route = await self._route(
            self.get_to_handle_from_request(request),
            meta,
        )
        failed = meta.get("_response_prepare_failure")
        if failed is not None and failed["response_handle"] == route:
            return
        self._require_enabled()
        try:
            result = OutboundResult.from_mapping(
                await self.channel_process.call(
                    "channel.response.prepare",
                    {
                        **self._identity().to_mapping(),
                        "response_handle": route,
                        "delivery_id": hashlib.sha256(
                            (route + ":prepare").encode(),
                        ).hexdigest(),
                    },
                ),
            )
            if result.state.value != "acknowledged":
                error = ChannelDeliveryError(result)
                if error.side_effect_possible:
                    meta["_reply_unknown"] = True
                    raise error
                meta[f"_reply_failed"] = True
                if scope is not None:
                    scope[f"_reply_failed"] = True
                meta["_response_prepare_failure"] = {
                    "response_handle": route,
                    "result": result.to_mapping(),
                }
                self._record_diagnostic(
                    self._safe_reason_code(error.reason_code)
                    or f"RESPONSE_PREPARE_FAILED",
                )
                return
        except (ChannelCallUnknown, asyncio.CancelledError):
            meta["_reply_unknown"] = True
            raise
        except RpcError as exc:
            if _rpc_result_unknown(exc):
                meta["_reply_unknown"] = True
            raise

    def _stream_text(self, stream_type, text, meta, send_format=None):
        if stream_type == "reasoning" and text:
            text = "💭 " + text
        policy = send_format or SendFormatPolicy()
        metadata_prefix, configured_prefix = self._reply_prefixes(meta, policy)
        prefix = (
            metadata_prefix or configured_prefix
            if policy.stream_prefix
            else ""
        )
        return prefix + "  " + text if prefix and text else text

    def _stream_flush_timeout(self):
        # The supervisor bounds each outbound RPC by the selected send budget
        # plus receipt margin. Base must join that same operation unchanged.
        return None

    async def on_streaming_start(
        self,
        request,
        to_handle,
        event,
        send_meta,
        stream_type,
        accumulated_text="",
    ):
        policy = await self._response_policy(to_handle, send_meta)
        if not policy.streaming:
            return
        try:
            delivery = await self._send_operation(
                to_handle,
                send_meta,
                "stream.start",
                _stream_event=event,
                stream_type=stream_type,
                sequence=0,
                accumulated_text=self._stream_text(
                    stream_type,
                    "...",
                    send_meta,
                    policy.send_format,
                ),
            )
        except ChannelDeliveryError as exc:
            if exc.side_effect_possible:
                raise
            return
        if delivery is None:
            return
        send_meta.setdefault("_isolated_streams", {})[stream_type] = {
            "delivery_id": delivery,
            "sequence": 0,
            "last_preview_at": None,
        }

    async def on_streaming_delta(
        self,
        request,
        to_handle,
        event,
        send_meta,
        stream_type,
        accumulated_text="",
    ):
        state = send_meta.get("_isolated_streams", {}).get(stream_type)
        if state:
            now = time.monotonic()
            previous = state.get("last_preview_at")
            if (
                state.get("preview_full")
                or previous is not None
                and now - previous < 0.2
            ):
                return
            state["last_preview_at"] = now
            policy = await self._response_policy(to_handle, send_meta)
            state["sequence"] += 1
            try:
                await self._send_operation(
                    to_handle,
                    send_meta,
                    "stream.delta",
                    _stream_event=event,
                    stream_type=stream_type,
                    target_delivery_id=state["delivery_id"],
                    sequence=state["sequence"],
                    accumulated_text=self._stream_text(
                        stream_type,
                        accumulated_text,
                        send_meta,
                        policy.send_format,
                    ),
                )
            except ChannelDeliveryError as exc:
                if (
                    exc.state == "failed"
                    and exc.reason_code == "STREAM_OPEN_REJECTED"
                ):
                    # Lazy opening failed before creating a platform stream.
                    logger.info(
                        f"{self.channel} stream open rejected at "
                        f"stream.delta; using non-streaming reply path",
                    )
                    send_meta["_isolated_streams"].pop(stream_type, None)
                    return
                if (
                    exc.state != "failed"
                    or exc.reason_code != "RESPONSE_STATE_CAPACITY"
                ):
                    raise
                state["preview_full"] = True

    async def on_streaming_end(
        self,
        request,
        to_handle,
        event,
        send_meta,
        stream_type,
        accumulated_text="",
    ):
        state = send_meta.get("_isolated_streams", {}).get(stream_type)
        if state:
            policy = await self._response_policy(to_handle, send_meta)
            state["sequence"] += 1
            try:
                await self._send_operation(
                    to_handle,
                    send_meta,
                    "stream.end",
                    _stream_event=event,
                    stream_type=stream_type,
                    target_delivery_id=state["delivery_id"],
                    sequence=state["sequence"],
                    accumulated_text=self._stream_text(
                        stream_type,
                        accumulated_text,
                        send_meta,
                        policy.send_format,
                    ),
                )
            except ChannelDeliveryError as exc:
                if (
                    exc.state != "failed"
                    or exc.reason_code != "STREAM_OPEN_REJECTED"
                ):
                    raise
                logger.info(
                    f"{self.channel} stream open rejected at stream.end; "
                    f"using non-streaming reply path",
                )
                send_meta["_isolated_streams"].pop(stream_type, None)
            else:
                send_meta["_last_delivery_id"] = state["delivery_id"]
                send_meta["_isolated_streams"].pop(stream_type, None)
                return
        # With no open card, a content-index split is still a candidate.
        # Its text is also present in the eventual completed message.
        if (
            accumulated_text.strip()
            and getattr(event, "object", None) != "content"
            and not self._superseded_text(event)
        ):
            text = (
                f"💭 {accumulated_text}"
                if stream_type == "reasoning"
                else accumulated_text
            )
            await self.send_content_parts(
                to_handle,
                [{"type": "text", "text": text}],
                send_meta,
            )

    async def on_event_message_completed(
        self,
        request,
        to_handle,
        event,
        send_meta,
    ):
        scope = self._response_context.get()
        if scope is not None:
            scope.pop("ordinary_event", None)
        if await self._send_control_resolution(
            request,
            to_handle,
            event,
            send_meta,
        ):
            return
        metadata = getattr(event, "metadata", None) or {}
        metadata = metadata.get("metadata", metadata)
        if metadata.get(
            "message_type",
        ) == "tool_guard_approval" and metadata.get("approval_request_id"):
            content = getattr(event, "content", None) or []
            body = (
                content
                if isinstance(content, str)
                else "".join(
                    (
                        part.get("text", "")
                        if isinstance(part, dict)
                        else getattr(part, "text", "")
                    )
                    for part in content
                )
            )
            await self._send_operation(
                to_handle,
                send_meta,
                "message.create",
                approval=_approval_card_params(metadata),
                content_parts=[{"type": "text", "text": body}],
            )
        else:
            if scope is not None and self._model_fallback_events(event):
                scope["ordinary_event"] = (
                    asyncio.current_task(),
                    event,
                    send_meta,
                )
            await self._ordinary_event_delivery(
                to_handle,
                send_meta,
                self._send_completed_event,
                request,
                to_handle,
                event,
                send_meta,
            )

    async def _ordinary_event_delivery(
        self,
        to_handle,
        send_meta,
        send,
        *args,
    ):
        identity = self._identity()
        isolated = self._is_isolated_reply_scope()
        try:
            policy = await self._response_policy(to_handle, send_meta)
        except _ResponseOpenDeliveryError as exc:
            if not isolated and not exc.continue_on_delivery_error:
                raise ChannelDeliveryError(exc.result) from exc
            self._require_enabled()
            if self._identity() != identity:
                raise _ChannelLifecycleError(
                    OutboundResult(
                        f"unroutable",
                        DeliveryState.FAILED,
                        f"STALE_GENERATION",
                    ),
                ) from exc
            health = self.channel_process.health_snapshot()
            if (
                not self._ingress_open
                or self._text_merge_stopping
                or health[f"state"] != f"ready"
                or health[f"platform_state"] != f"connected"
            ):
                raise _ChannelLifecycleError(
                    OutboundResult(
                        f"unroutable",
                        DeliveryState.FAILED,
                        f"CHANNEL_NOT_CONNECTED",
                    ),
                ) from exc
            delivery_error = ChannelDeliveryError(exc.result)
            if isolated:
                raise delivery_error from exc
            self._record_continued_delivery_error(
                send_meta,
                delivery_error,
            )
            return
        try:
            return await send(*args)
        except ChannelDeliveryError as exc:
            if (
                isolated
                or isinstance(exc, _ChannelLifecycleError)
                or not policy.continue_on_delivery_error
            ):
                raise
            self._record_continued_delivery_error(send_meta, exc)

    def _record_continued_delivery_error(self, send_meta, exc):
        # Finish the Agent's event stream without claiming delivery.
        send_meta["_reply_failed"] = True
        self._record_diagnostic(
            (
                "EVENT_DELIVERY_UNKNOWN"
                if exc.side_effect_possible
                else "EVENT_DELIVERY_FAILED"
            ),
        )

    async def _send_model_fallback_notice(
        self,
        to_handle,
        event,
        send_meta,
        *,
        dispatched=None,
    ):
        scope = self._response_context.get()
        ordinary = scope.get("ordinary_event") if scope is not None else None
        parent = super()._send_model_fallback_notice
        if ordinary is None or not (
            ordinary[0] is asyncio.current_task()
            and ordinary[1] is event
            and ordinary[2] is send_meta
        ):
            return await parent(
                to_handle,
                event,
                send_meta,
                dispatched=dispatched,
            )
        try:
            await self._ordinary_event_delivery(
                to_handle,
                send_meta,
                partial(parent, dispatched=dispatched),
                to_handle,
                event,
                send_meta,
            )
        finally:
            scope.pop("ordinary_event", None)

    async def on_event_content(self, request, to_handle, event, send_meta):
        if (
            getattr(event, "type", None) == ContentType.DATA
            and getattr(event, "status", None) == RunStatus.InProgress
            and isinstance(getattr(event, "data", None), dict)
            and "output" in event.data
            and (
                await self._response_policy(to_handle, send_meta)
            ).content_source
            == "semantic"
        ):
            if self._display_config.show_tool_results:
                body = self._format_stream_tool_output_body(event)
                if body:
                    await self._send_operation(
                        to_handle,
                        send_meta,
                        "message.create",
                        content_source="structured",
                        content_parts=[
                            {"type": "text", "text": body, "role": "rendered"},
                        ],
                    )
            return True
        return await super().on_event_content(
            request,
            to_handle,
            event,
            send_meta,
        )

    async def _send_completed_event(
        self,
        request,
        to_handle,
        event,
        send_meta,
    ):
        policy = await self._response_policy(to_handle, send_meta)
        if policy.content_source == "semantic":
            from .structured_content import project_structured_content

            parts = project_structured_content(self._renderer, event)
            if parts:
                await self._send_operation(
                    to_handle,
                    send_meta,
                    "message.create",
                    content_source="structured",
                    content_parts=parts,
                )
        elif RAW_COMPLETED_TEXT_CAPABILITY in self.descriptor.capabilities:
            # Raw text bypasses the renderer, so apply the reasoning display
            # setting before a worker can treat it as an ordinary answer.
            if (
                self._resolve_stream_type(event) == "reasoning"
                and not self._display_config.show_thinking
            ):
                return
            parts, sources = project_completed_text(
                event,
                policy.raw_completed_text or "content",
            )
            if (
                parts
                or sources is not None
                and sources.error_source is not None
            ):
                fields = {"content_source": "event", "content_parts": parts}
                if sources is not None:
                    fields["raw_completed_text_sources"] = sources.to_mapping()
                await self._send_operation(
                    to_handle,
                    send_meta,
                    "message.create",
                    **fields,
                )
        elif SEMANTIC_PARTS_CAPABILITY in self.descriptor.capabilities:
            parts = []
            for item in self._renderer.message_to_semantic_parts(event):
                value = item.part.model_dump(mode="json", exclude_none=True)
                kind = value["type"]
                if kind in {"text", "refusal"}:
                    part = {"type": "text", "text": value[kind]}
                else:
                    locator = "data" if kind == "audio" else kind + "_url"
                    if item.role == "message" and not value.get(locator):
                        # A runtime-only reference has no transport locator.
                        # Rendered tool media still undergoes strict
                        # validation.
                        continue
                    part = {
                        key: value[key]
                        for key in (
                            "type",
                            locator,
                            "filename",
                            "mime_type",
                            "format",
                        )
                        if key in value
                    }
                parts.append(
                    {**validate_content_part(part), "role": item.role},
                )
            if parts:
                await self._send_operation(
                    to_handle,
                    send_meta,
                    "message.create",
                    content_source="event",
                    content_parts=parts,
                )
        else:
            await super().on_event_message_completed(
                request,
                to_handle,
                event,
                send_meta,
            )

    def _control_result(self, request, send_meta):
        from qwenpaw._control_state import ControlCommandState

        if not isinstance(request, AgentRequest):
            return None
        state = request._channel_control_state
        if (
            not isinstance(state, ControlCommandState)
            or not isinstance(state.resolution, ApprovalResolutionParams)
            or APPROVAL_RESOLUTION_CAPABILITY
            not in self.descriptor.capabilities
        ):
            return None
        binding = state.binding
        identity = self._identity()
        result = state.resolution
        if (
            binding.channel_key != identity.channel_key
            or binding.instance_id != identity.instance_id
            or binding.generation != identity.generation
            or binding.response_handle != send_meta.get("response_handle")
            or binding.session_id != request.session_id
            or binding.root_session_id != request.root_session_id
            or binding.user_id != request.user_id
            or result.actor_user_id != binding.user_id
            or binding.agent_id
            != (getattr(self._workspace, "agent_id", None) or "default")
            or (
                binding.source_request_id
                and binding.source_request_id != result.request_id
            )
        ):
            return None
        return state

    async def _send_control_resolution(
        self,
        request,
        to_handle,
        event,
        send_meta,
    ):
        state = self._control_result(request, send_meta)
        if state is None:
            return False
        result, state.resolution = state.resolution, None
        content = event.content or []
        body = (
            content
            if isinstance(content, str)
            else "".join(
                (
                    part.get("text", "")
                    if isinstance(part, dict)
                    else getattr(part, "text", "")
                )
                for part in content
            )
        )
        await self._send_operation(
            to_handle,
            send_meta,
            "message.create",
            approval_resolution=result.to_mapping(),
            content_parts=[{"type": "text", "text": body}] if body else [],
        )
        return True

    async def _dispatch_streaming_event(
        self,
        request,
        to_handle,
        event,
        send_meta,
        msg_id_to_stream_type,
        streaming_buffers,
    ):
        if self._control_result(request, send_meta) is not None:
            if event.object == "message" and event.status == "completed":
                return await self._send_control_resolution(
                    request,
                    to_handle,
                    event,
                    send_meta,
                )
            if event.object in {"message", "content"}:
                return True
        return await super()._dispatch_streaming_event(
            request,
            to_handle,
            event,
            send_meta,
            msg_id_to_stream_type,
            streaming_buffers,
        )

    async def _on_process_completed(self, request, to_handle, send_meta):
        self._require_enabled()
        await self._flush_response_text(send_meta.get("response_handle"))
        scope = self._response_context.get()
        if send_meta.get(f"_reply_failed") or (
            scope is not None and scope.get(f"_reply_failed")
        ):
            # The Agent completed, but this response has failed delivery.
            # Its original unknown fence and failed finish outcome remain.
            return
        if send_meta.get("_reply_unknown"):
            raise ChannelDeliveryError(
                OutboundResult(
                    "unsettled",
                    DeliveryState.UNKNOWN,
                    "PLATFORM_RESULT_UNKNOWN",
                ),
            )
        if (
            not send_meta.get("_last_delivery_id")
            or not (
                await self._response_policy(to_handle, send_meta)
            ).completion_reaction
        ):
            return
        self._require_enabled()
        try:
            result = OutboundResult.from_mapping(
                await self.channel_process.call(
                    "channel.reaction",
                    {
                        **self._identity().to_mapping(),
                        "delivery_id": uuid.uuid4().hex,
                        "to_handle": send_meta["response_handle"],
                        "target_delivery_id": send_meta["_last_delivery_id"],
                        "reaction": "completed",
                    },
                ),
            )
            if result.state.value != "acknowledged":
                error = ChannelDeliveryError(result)
                if error.side_effect_possible:
                    send_meta["_reply_unknown"] = True
                raise error
        except (ChannelCallUnknown, asyncio.CancelledError):
            send_meta["_reply_unknown"] = True
            raise
        except RpcError as exc:
            if _rpc_result_unknown(exc):
                send_meta["_reply_unknown"] = True
            raise

    async def _notify_run(self, meta, phase, status):
        cycle = meta.get("_sdk_cycle")
        if cycle is None:
            return
        try:
            async with asyncio.timeout(_RUN_NOTIFICATION_TIMEOUT):
                while True:
                    result = await self.channel_process.call(
                        "channel.run.event",
                        {
                            **self._identity().to_mapping(),
                            **cycle,
                            "phase": phase,
                            "status": status,
                        },
                        timeout=6,
                    )
                    if phase != "end" or result.get("status") != "pending":
                        break
                    await asyncio.sleep(0.05)
            if result.get("status") != "complete":
                self._record_diagnostic(
                    (
                        "RUN_NOTIFICATION_PENDING"
                        if result.get("status") == "pending"
                        else "RUN_NOTIFICATION_FAILED"
                    ),
                )
        except TimeoutError:
            # Finish still records the outcome, while the worker retains
            # its pending notification and route until cleanup completes.
            self._record_diagnostic("RUN_NOTIFICATION_PENDING")
        except Exception:
            self._record_diagnostic("RUN_NOTIFICATION_FAILED")

    async def _finish_cycle(self, meta, outcome):
        handles = tuple(dict.fromkeys(_response_handles(meta)))
        run = current_run.get()
        try:
            if outcome == "cancelled" and run is not None and run.stopping:
                # Flush eligible facts before releasing the old reply route.
                # The text buffer filters superseded fragments at dispatch.
                for handle in handles:
                    await self._run_delivery_hook(
                        None,
                        meta,
                        "response_flush",
                        self._flush_response_text(handle),
                    )
        finally:
            if meta.get("_sdk_cycle"):
                if outcome == "cancelled":
                    for handle in handles:
                        await self._cancel_response_text(handle)
                await self._notify_run(meta, "end", outcome)
            await self._finish_route(meta, outcome)

    @asynccontextmanager
    async def _response_scope(self, meta, *, isolate_delivery_errors=False):
        scope = {
            "meta": meta,
            f"isolate_delivery_errors": isolate_delivery_errors,
        }
        token = self._response_context.set(scope)
        outcome = "completed"
        try:
            yield
            # Unlike best-effort route cleanup, a proactive flush is part of
            # the requested send and its failure must reach that caller.
            current = scope["meta"]
            try:
                await self._flush_response_text(current.get("response_handle"))
            except Exception as flush_error:
                if not isolate_delivery_errors:
                    raise
                self._handle_delivery_error(
                    None,
                    current,
                    f"response_scope_flush",
                    flush_error,
                )
        except (asyncio.CancelledError, GeneratorExit):
            outcome = "cancelled"
            raise
        except BaseException:
            outcome = "failed"
            raise
        finally:
            current = scope["meta"]
            current.pop("_sdk_cycle", None)
            if "run" in scope:
                current["_sdk_cycle"] = scope["run"]
            for key in (f"_reply_failed", f"_reply_unknown"):
                if scope.get(key):
                    current[key] = True
            scope.pop("ordinary_event", None)
            merge_owned = (
                current.get("_text_merge_error") is not None
                or current.get("response_handle") in self._text_merge
                or any(
                    handle in self._text_merge
                    for handle in current.get("_merged_response_handles", ())
                )
            )
            if outcome == "completed" and (
                current.get("_reply_failed") or current.get("_reply_unknown")
            ):
                outcome = "failed"

            async def finish():
                try:
                    await self._finish_cycle(current, outcome)
                except Exception as cleanup_error:
                    self._record_finish_failure(cleanup_error)
                    if merge_owned and not isolate_delivery_errors:
                        raise

            try:
                if current.get("response_handle"):
                    # The driver still owns the route until finish returns.
                    await run_async_to_completion(finish())
            finally:
                self._response_context.reset(token)

    async def discard_session_input(self, request, outcome, retained=()):
        """Finish the exact worker routes of inputs consumed without a native run."""
        meta = getattr(request, "channel_meta", None) or {}
        await self._finish_route(
            meta,
            outcome,
            _retained_response_handles(retained),
        )

    async def _consume_request(self, request, payload):
        # Base calls this only after debounce and the host access gate.
        meta = getattr(request, "channel_meta", None) or {}
        request.channel_meta = meta
        async with self._response_scope(meta, isolate_delivery_errors=True):
            await super()._consume_request(request, payload)

    async def _run_process_loop(self, request, to_handle, send_meta):
        # Preparation can add policy, delivery state or a newly opened route.
        request_meta = getattr(request, "channel_meta", None) or {}
        if "bot_prefix" in request_meta and request_meta is not send_meta:
            send_meta.pop("_bot_prefix_from_config", None)
        send_meta.update(request_meta)
        request.channel_meta = send_meta
        scope = self._response_context.get()
        if scope is not None:
            scope["meta"] = send_meta
            await super()._run_process_loop(request, to_handle, send_meta)
        else:
            async with self._response_scope(
                send_meta,
                isolate_delivery_errors=True,
            ):
                await super()._run_process_loop(request, to_handle, send_meta)

    async def stream_one(self, payload):
        meta = (
            dict(payload.get("meta") or {})
            if isinstance(payload, dict)
            else dict(getattr(payload, "channel_meta", None) or {})
        )
        async with self._response_scope(meta, isolate_delivery_errors=True):
            iterator = super().stream_one(payload)
            try:
                async for item in iterator:
                    yield item
            finally:
                await iterator.aclose()
