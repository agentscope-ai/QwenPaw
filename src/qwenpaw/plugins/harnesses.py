# -*- coding: utf-8 -*-
"""Public, vendor-independent harness declarations and invocation values.

Factories run on the host event loop when a backend is first used. Keep
construction free of blocking discovery; offload bounded filesystem work
inside asynchronous backend operations instead.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, fields
from enum import Enum
from pathlib import Path
from typing import Any, Literal, Protocol, TYPE_CHECKING

from pydantic import SecretStr

from .errors import SDKError
from .resources import ResourceScope
from .storage import PluginStorage
from .tools import ConfigField

if TYPE_CHECKING:
    from .logging import PluginLogger

MCPTransport = Literal["stdio", "streamable_http", "sse"]
MCPToolPolicy = Literal["allow", "ask", "deny"]
HarnessApprovalMode = Literal[
    "read-only",
    "ask",
    "workspace-ask",
    "auto",
    "workspace",
    "full-access",
]
HarnessApprovalDecision = Literal[
    "approved",
    "rejected",
    "cancelled",
    "timeout",
]


class HarnessOperationNotSupportedError(SDKError):
    """The backend does not support the requested operation."""


class HarnessAttachmentKind(str, Enum):
    IMAGE = "image"
    FILE = "file"


class HarnessEventKind(str, Enum):
    SESSION_BOUND = "session_bound"
    TURN_BOUNDARY = "turn_boundary"
    INPUT_ACCEPTED = "input_accepted"
    TEXT_DELTA = "text_delta"
    REASONING_DELTA = "reasoning_delta"
    TOOL_STARTED = "tool_started"
    TOOL_PROGRESS = "tool_progress"
    TOOL_COMPLETED = "tool_completed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    ERROR = "error"


class HarnessHistoryKind(str, Enum):
    USER = "user"
    MESSAGE = "message"
    REASONING = "reasoning"
    TOOL_CALL = "tool_call"
    TOOL_OUTPUT = "tool_output"


@dataclass(frozen=True)
class HarnessAttachment:
    kind: HarnessAttachmentKind
    path: Path
    name: str = ""


@dataclass(frozen=True)
class HarnessEvent:
    kind: HarnessEventKind
    text: str = ""
    item_id: str = ""
    tool_name: str = ""
    data: dict[str, Any] = field(default_factory=dict)


def public_harness_error(value: Any) -> dict[str, str] | None:
    """Build the live and stored error from public fields, never raw provider prose."""
    if not isinstance(value, dict):
        return None
    if value.get("code") == "harness_provider_quota":
        result = {
            "code": "harness_provider_quota",
            "message": "The provider's usage limit has been reached.",
        }
        reset = value.get("reset_at")
        if isinstance(reset, str) and re.fullmatch(
            r"[0-9]{1,2}(?::[0-5][0-9])?(?:am|pm)? \([A-Za-z0-9_+/-]{1,64}\)",
            reset,
        ):
            result["reset_at"] = reset
            result["message"] += f" Expected reset at {reset}."
        return result
    if value.get("code") != "harness_provider_refusal":
        return None
    result = {"code": "harness_provider_refusal"}
    message = "The provider received this request and declined to complete it."
    if value.get("reason") == "reasoning_extraction":
        result["reason"] = "reasoning_extraction"
        message += " (reasoning_extraction)"
    request_id = value.get("request_id")
    if isinstance(request_id, str) and re.fullmatch(
        r"req_[A-Za-z0-9]{1,96}",
        request_id,
    ):
        result["request_id"] = request_id
        message += f" Request ID: {request_id}"
    result["message"] = message
    return result


@dataclass(frozen=True)
class HarnessHistoryItem:
    kind: HarnessHistoryKind
    text: str = ""
    item_id: str = ""
    tool_name: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HarnessCommand:
    name: str
    description: str = ""
    accepts_arguments: bool = False


# A chat's permission that is none of its Harness's presets goes by one of
# these: a preset that is no longer offered, whatever the Harness does by
# itself, and Agent settings that match no preset.
_RESERVED_PRESET_IDS = ("unavailable", "inherited")
_RESERVED_PRESET_PREFIX = "custom:"


@dataclass(frozen=True)
class HarnessApprovalPreset:
    """A Harness's own permission preset. Mode compares choices within it."""

    # With session_handoff, a chat saves this ID as its permission. It may not
    # be "unavailable" or "inherited", or begin with "custom:".
    id: str
    name: str
    description: str = ""
    settings: dict[str, Any] = field(default_factory=dict)
    # "ask" requires approval before edits. "workspace-ask" permits edits
    # inside the workspace without prompting. Declare it with session_handoff:
    # a preset without one is not known to allow writes, and a user's Console
    # chat then runs without external MCP tools.
    mode: HarnessApprovalMode | None = None
    is_default: bool = False


@dataclass(frozen=True)
class HarnessCapabilities:
    authentication: bool = False
    model_selection: bool = False
    reasoning_effort: bool = False
    reasoning_stream: bool = False
    tool_stream: bool = False
    session_resume: bool = False
    workspace_ui: bool = False
    native_skills_ui: bool = False
    native_tools_ui: bool = False
    native_mcp_ui: bool = False
    loop_modes: bool = False
    attachments: bool = False
    context_usage: bool = False
    skills_commands: bool = False
    qwenpaw_skills_projection: bool = False
    qwenpaw_mcp_projection: bool = False
    provider_skills_discovery: bool = False
    provider_mcp_discovery: bool = False
    mcp_tool_allowlist: bool = False
    fork_mode: Literal["none", "latest", "turn"] = "none"
    external_history: bool = False
    commands: tuple[HarnessCommand, ...] = ()
    approval_presets: tuple[HarnessApprovalPreset, ...] = ()
    session_handoff: bool = False
    verified_resume: bool = False
    # The budget callback limits size only. Inline readers need only prompt.
    handoff_transport: Literal["inline", "native", "document"] = "inline"
    attachment_paths: bool = False
    # Discover native modes on explicit selection, separately from a
    # chat's preset. The plugin verifies the choice each turn.
    session_modes: bool = False

    def __post_init__(self):
        for attribute in fields(self):
            value = getattr(self, attribute.name)
            if attribute.name in {"commands", "approval_presets"}:
                expected = (
                    HarnessCommand
                    if attribute.name == "commands"
                    else HarnessApprovalPreset
                )
                if not isinstance(value, tuple) or not all(
                    isinstance(item, expected) for item in value
                ):
                    raise SDKError(
                        f"{attribute.name} must be a tuple of "
                        f"{expected.__name__}",
                    )
            elif attribute.name == "fork_mode":
                if value not in {"none", "latest", "turn"}:
                    raise SDKError("Invalid native fork mode")
            elif attribute.name == "handoff_transport":
                if value not in ("inline", "native", "document"):
                    raise SDKError("Invalid handoff transport")
            elif not isinstance(value, bool):
                raise SDKError(f"{attribute.name} must be boolean")
        if not self.session_handoff and (
            self.verified_resume or self.handoff_transport != "inline"
        ):
            raise SDKError("Handoff capabilities require session_handoff")
        # Only the chats of such a Harness save a preset. Any other plugin
        # keeps the IDs that it always had.
        for preset in self.approval_presets if self.session_handoff else ():
            if preset.id in _RESERVED_PRESET_IDS or preset.id.startswith(
                _RESERVED_PRESET_PREFIX,
            ):
                raise SDKError(
                    f"Approval preset ID {preset.id!r} is reserved",
                )


@dataclass(frozen=True)
class HarnessModel:
    id: str
    name: str
    description: str = ""
    is_default: bool = False
    reasoning_efforts: tuple[str, ...] = ()
    default_reasoning_effort: str | None = None


@dataclass(frozen=True)
class HarnessDiscoveredMCPServer:
    name: str
    provider_id: str
    transport: str
    enabled: bool
    auth_status: str = ""
    read_only: bool = True
    scope: str = "provider"


@dataclass(frozen=True)
class HarnessDiscoveredSkill:
    name: str
    provider_id: str
    description: str = ""
    source: str = ""
    enabled: bool = True
    read_only: bool = True
    scope: str = "provider"


@dataclass(frozen=True)
class HarnessStatus:
    installed: bool = False
    authenticated: bool = False
    account: dict[str, Any] | None = None
    runtime_path: str | None = None
    runtime_source: str | None = None
    error: str | None = None
    available: bool = False
    # Set when the runtime needs an account even if login happens in its CLI.
    requires_authentication: bool | None = None
    session_modes: tuple[HarnessApprovalPreset, ...] = ()


@dataclass(frozen=True)
class HarnessLogin:
    """Backend-owned JSON login metadata, preserving vendor wire fields."""

    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HarnessSkillDefinition:
    name: str
    directory: Path
    description: str = ""
    revision: str = ""


class _SecretMapping(dict):
    """Read-only credential mapping compatible with dataclasses.asdict."""

    def __init__(self, values=()):
        super().__init__(
            (key, value if isinstance(value, SecretStr) else SecretStr(value))
            for key, value in dict(values).items()
        )

    def _readonly(self, *args, **kwargs):
        raise TypeError("Harness credentials are read-only")

    __setitem__ = __delitem__ = clear = pop = popitem = _readonly
    setdefault = update = __ior__ = _readonly

    def __deepcopy__(self, memo):
        return type(self)(self)


@dataclass(frozen=True)
class HarnessMCPServerDefinition:
    name: str
    display_name: str
    transport: MCPTransport
    command: str = ""
    args: tuple[str, ...] = ()
    cwd: Path | None = None
    url: str = ""
    env: dict[str, SecretStr] = field(default_factory=dict)
    headers: dict[str, SecretStr] = field(default_factory=dict)
    tools: tuple[str, ...] | None = None
    tool_policies: dict[str, MCPToolPolicy] = field(default_factory=dict)
    default_policy: MCPToolPolicy = "ask"
    credential_revision: str = ""
    runtime_revision: str = ""

    def __post_init__(self):
        # Copy, wrap and freeze credentials so later mutation cannot expose
        # plaintext through repr or generic dataclass serialization.
        for attribute in ("env", "headers"):
            object.__setattr__(
                self,
                attribute,
                _SecretMapping(getattr(self, attribute)),
            )

    def revealed_env(self) -> dict[str, str]:
        return {
            key: value.get_secret_value() for key, value in self.env.items()
        }

    def revealed_headers(self) -> dict[str, str]:
        return {
            key: value.get_secret_value()
            for key, value in self.headers.items()
        }

    def fingerprint_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "transport": self.transport,
            "command": self.command,
            "args": self.args,
            "cwd": str(self.cwd or ""),
            "url": self.url,
            "env_keys": sorted(self.env),
            "header_keys": sorted(self.headers),
            "tools": self.tools,
            "tool_policies": self.tool_policies,
            "default_policy": self.default_policy,
            "credential_revision": self.credential_revision,
            "runtime_revision": self.runtime_revision,
        }


@dataclass(frozen=True)
class HarnessRuntimeCapabilities:
    skills: tuple[HarnessSkillDefinition, ...] = ()
    mcp_servers: tuple[HarnessMCPServerDefinition, ...] = ()

    @property
    def fingerprint(self) -> str:
        payload = {
            "skills": [
                {
                    "name": skill.name,
                    "directory": str(skill.directory),
                    "revision": skill.revision,
                }
                for skill in self.skills
            ],
            "mcp_servers": [
                server.fingerprint_payload() for server in self.mcp_servers
            ],
        }
        return hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode(),
        ).hexdigest()


@dataclass(frozen=True)
class HarnessContext:
    plugin_id: str
    generation: int
    workspace_id: str
    workspace_dir: Path
    state_dir: Path
    storage: PluginStorage
    resources: ResourceScope
    logger: PluginLogger


@dataclass(frozen=True)
class HarnessApprovalSummary:
    tool_name: str
    title: str
    description: str = ""
    parameters: dict[str, Any] = field(default_factory=dict)
    severity: str = ""

    def __post_init__(self):
        # Approval crosses a host boundary; retain only a JSON snapshot.
        try:
            snapshot = json.loads(json.dumps(self.parameters, allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise SDKError(
                "Approval parameters must contain only JSON values",
            ) from exc
        if not isinstance(snapshot, dict):
            raise SDKError("Approval parameters must be a JSON object")
        object.__setattr__(self, "parameters", snapshot)


@dataclass(frozen=True)
class HarnessCallContext:
    """Invocation values with a fresh deep copy of all effective settings."""

    request_id: str
    session_id: str
    user_id: str
    channel: str
    cwd: Path
    settings: dict[str, Any]
    runtime_capabilities: HarnessRuntimeCapabilities | None
    resources: ResourceScope
    deadline: float | None = None
    cancelled: bool = False
    _request_approval: (
        Callable[..., Awaitable[HarnessApprovalDecision]] | None
    ) = field(default=None, repr=False, compare=False)

    # Slash commands can act on the same host-owned native thread as ordinary turns.
    managed_session: bool = False
    thread_binding: HarnessThreadBinding | None = None

    async def request_approval(
        self,
        summary: HarnessApprovalSummary,
        *,
        timeout: float,
    ) -> HarnessApprovalDecision:
        if self.cancelled:
            return "cancelled"
        if self._request_approval is None:
            raise HarnessOperationNotSupportedError(
                "Approval is unavailable in this call",
            )
        return await self._request_approval(summary, timeout=timeout)


@dataclass(frozen=True)
class HarnessRunRequest:
    prompt: str
    attachments: tuple[HarnessAttachment, ...] = ()
    prepared: HarnessPreparedTurn | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    # Report the native input ID only after the CLI acknowledged an interrupt.
    # The next admission must still verify this exact interrupted thread tip.
    on_interrupt: Callable[[str], None] | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    # Only populated for a prepared session offering document handoff.
    history: str = field(default="", repr=False)
    history_path: Path | None = field(default=None, repr=False)


@dataclass(frozen=True)
class HarnessThreadBinding:
    """Last native thread registered for this chat, backend and working directory."""

    namespace: str | None
    thread_id: str
    receipt: str | None = None
    legacy: bool = False
    legacy_fork_parent: str | None = None
    interrupted: bool = False
    # The plugin named ``receipt`` in the data of the ERROR that ended this
    # turn: the turn failed, and the thread goes on after it.
    failed: bool = False
    # The account that the thread is known to have run under last, also where
    # ``namespace`` is None. Another one must not resume it.
    account: str | None = None
    # Only previously delivered, read-only snapshots for this exact thread.
    # Map their absolute paths to the original (device, inode, ctime_ns).
    history_files: dict[str, tuple[int, int, int]] = field(
        default_factory=dict,
        repr=False,
        compare=False,
    )


@dataclass(frozen=True)
class HarnessPreparedTurn:
    """An open submission handle and the native facts the adapter can verify."""

    namespace: str | None
    thread_id: str
    handle: Any = field(repr=False, compare=False)
    # Optional: takes the prompt, and returns how many UTF-8 bytes of history
    # this turn has room for, whatever the transport. The host asks only when
    # it has missing history to deliver. Without this the history gets 128 KiB,
    # which is a default and not a maximum. Under 2048 it still gets 2048
    # bytes, to have room for a note and for references to what is left out.
    # So 0 means the smallest handoff, not none. Document handoff instead
    # moves any history over the requested limit to a read-only file.
    handoff_budget: Callable[[str], Awaitable[int]] | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    # The account that runs this turn. It is named also where ``namespace``
    # is None because the thread is from before accounts were recorded.
    account: str | None = None

    @staticmethod
    def history_bytes(available_tokens: int, prompt: str) -> int:
        """Estimate a UTF-8 budget without a tokenizer or another model call."""
        # Allow two bytes per token for mixed text, hold back a quarter for
        # token-dense inputs, and reserve the current question and reply.
        return max(
            0,
            (available_tokens - 4096) * 3 // 2 - len(prompt.encode()),
        )

    def __post_init__(self):
        if not isinstance(self.thread_id, str) or not self.thread_id.strip():
            raise SDKError("A prepared turn requires a native thread ID")
        if self.namespace is not None and not (
            isinstance(self.namespace, str) and self.namespace.strip()
        ):
            raise SDKError("A native namespace must be nonempty when supplied")


class HarnessBackend(Protocol):
    """Submit all user turns via run_turn(context, request).

    session_handoff adds prepare_turn(context, binding), an async context
    manager yielding a HarnessPreparedTurn without submitting input. The host
    passes that exact handle in request.prepared. verified_resume adds
    verify_thread(context, *, binding), a read-only preflight. prepare_turn
    must independently verify the current owner and branch before yielding.
    With handoff_transport="native", inject_history(context, prepared, messages)
    receives role-tagged history before submission. The return type is bool.
    Return True after a confirmed write. Return False only when no item was
    written and inline fallback is safe. Raise on partial or unknown outcomes.
    None and all other non-boolean results abort the turn without fallback.
    With "document", consume request.history separately from
    prompt; history_path identifies a read-only snapshot when it did not fit.
    """

    async def status(self, context: HarnessCallContext) -> HarnessStatus:
        ...

    async def start_login(
        self,
        context: HarnessCallContext,
        *,
        device_code: bool = False,
    ) -> HarnessLogin:
        ...

    async def logout(self, context: HarnessCallContext) -> None:
        ...

    async def models(
        self,
        context: HarnessCallContext,
    ) -> tuple[HarnessModel, ...]:
        ...

    async def discover_skills(
        self,
        context: HarnessCallContext,
    ) -> tuple[HarnessDiscoveredSkill, ...]:
        ...

    async def discover_mcp(
        self,
        context: HarnessCallContext,
    ) -> tuple[HarnessDiscoveredMCPServer, ...]:
        ...

    def run_turn(
        self,
        context: HarnessCallContext,
        request: HarnessRunRequest,
    ) -> AsyncIterator[HarnessEvent]:
        ...

    async def run_command(
        self,
        context: HarnessCallContext,
        command: str,
        arguments: str,
    ) -> tuple[HarnessEvent, ...]:
        ...

    async def history(
        self,
        context: HarnessCallContext,
    ) -> tuple[HarnessHistoryItem, ...]:
        ...

    async def reset_session(self, context: HarnessCallContext) -> None:
        ...

    async def close(self) -> None:
        ...


class HarnessArchiveBackend(Protocol):
    async def list_external_threads(
        self,
        context: HarnessCallContext,
        *,
        limit: int,
        archived: bool,
    ) -> tuple[dict[str, Any], ...]:
        ...

    async def read_external_thread(
        self,
        context: HarnessCallContext,
        thread_id: str,
    ) -> tuple[HarnessHistoryItem, ...]:
        ...

    async def external_skill_records(
        self,
        context: HarnessCallContext,
    ) -> tuple[dict[str, Any], ...]:
        ...

    async def external_mcp_records(
        self,
        context: HarnessCallContext,
    ) -> tuple[dict[str, Any], ...]:
        ...


@dataclass(frozen=True)
class HarnessSpec:
    """Declare a lazy workspace backend and its constructor settings.

    ``instance_settings_keys`` selects the settings that determine instance
    reuse. The factory receives a fresh deep copy of declared, present keys;
    the default selects none. Every call still receives all effective
    settings in ``HarnessCallContext.settings``. Changing an instance setting
    replaces an idle backend and rejects replacement while it is busy.

    A settings-only declaration (create=None) manages named instances. Each
    executable instance has a stable, namespaced ID and sets instance_of to
    its manager's manifest ID. Only the plugin interprets its saved options.
    """

    id: str
    label: str
    create: Callable[
        [HarnessContext, dict[str, Any]],
        HarnessBackend | Awaitable[HarnessBackend],
    ] | None
    capabilities: HarnessCapabilities
    config_fields: tuple[ConfigField, ...] = ()
    description: str = ""
    icon: str = ""
    doc_url: str = ""
    instance_settings_keys: tuple[str, ...] = ()
    instance_of: str | None = None

    def __post_init__(self):
        if not isinstance(self.id, str) or not re.fullmatch(
            r"[a-z][a-z0-9_-]*",
            self.id,
        ):
            raise SDKError("Harness ID must match [a-z][a-z0-9_-]*")
        if self.id == "qwenpaw":
            raise SDKError("Harness ID 'qwenpaw' is reserved")
        if not isinstance(self.capabilities, HarnessCapabilities):
            raise SDKError("Harness capabilities must be HarnessCapabilities")
        if self.instance_of is not None and (
            not isinstance(self.instance_of, str)
            or not self.instance_of
            or not self.id.startswith(self.instance_of + "-")
            or self.create is None
        ):
            raise SDKError(
                "Harness instance must belong to its manager namespace",
            )
        if self.create is not None and not callable(self.create):
            raise SDKError("Harness create must be callable")
        if not isinstance(self.instance_settings_keys, tuple) or any(
            not isinstance(key, str) or not key
            for key in self.instance_settings_keys
        ):
            raise SDKError(
                "Harness instance_settings_keys must be a tuple "
                "of nonempty strings",
            )


__all__ = [
    "HarnessSpec",
    "HarnessContext",
    "HarnessCallContext",
    "HarnessApprovalSummary",
    "HarnessApprovalDecision",
    "HarnessRunRequest",
    "HarnessEvent",
    "HarnessEventKind",
    "HarnessHistoryItem",
    "HarnessHistoryKind",
    "HarnessAttachment",
    "HarnessAttachmentKind",
    "HarnessCapabilities",
    "HarnessCommand",
    "HarnessApprovalPreset",
    "HarnessModel",
    "HarnessStatus",
    "HarnessLogin",
    "HarnessDiscoveredSkill",
    "HarnessDiscoveredMCPServer",
    "HarnessRuntimeCapabilities",
    "HarnessSkillDefinition",
    "HarnessMCPServerDefinition",
    "HarnessBackend",
    "HarnessThreadBinding",
    "HarnessPreparedTurn",
    "HarnessArchiveBackend",
    "HarnessOperationNotSupportedError",
    "MCPTransport",
    "MCPToolPolicy",
]
