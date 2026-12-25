# -*- coding: utf-8 -*-
"""Codex implementation of the third-party agent adapter."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from contextlib import asynccontextmanager
from uuid import uuid4
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qwenpaw.plugins import SDKError
from qwenpaw.plugins.harnesses import (
    HarnessApprovalMode,
    HarnessApprovalSummary,
    HarnessAttachment,
    HarnessAttachmentKind,
    HarnessCallContext,
    HarnessContext,
    HarnessDiscoveredSkill,
    HarnessDiscoveredMCPServer,
    HarnessEvent,
    HarnessEventKind,
    HarnessHistoryItem,
    HarnessHistoryKind,
    HarnessLogin,
    HarnessModel,
    HarnessOperationNotSupportedError,
    HarnessPreparedTurn,
    HarnessThreadBinding,
    HarnessRunRequest,
    HarnessRuntimeCapabilities,
    HarnessStatus,
)
from .io_helpers import finish, run_io, stop_process
from .app_server import CodexAppServerClient, CodexAppServerError
from .projection import codex_server_name, project_runtime
from .discovery import CODEX_RUNTIME_NOT_FOUND

_TOOL_ITEM_TYPES = {
    "collabAgentToolCall",
    "commandExecution",
    "dynamicToolCall",
    "fileChange",
    "imageGeneration",
    "imageView",
    "mcpToolCall",
    "webSearch",
}

_TOOL_PROGRESS_METHODS = {
    "item/commandExecution/outputDelta": "delta",
    "item/fileChange/outputDelta": "delta",
    "item/mcpToolCall/progress": "message",
}

# CodexErrorInfo values for a request the provider declined or would not
# bill. The host keeps such a request out of the history given to others.
_PROVIDER_FAILURES = {
    **dict.fromkeys(
        (
            "cyberPolicy",
            "bioPolicy",
            "misalignmentPolicyViolation",
            "inferenceHookDenied",
        ),
        "provider_refusal",
    ),
    **dict.fromkeys(
        (
            "usageLimitExceeded",
            "sessionBudgetExceeded",
            "apiKeySpendLimitExceeded",
            "projectSpendLimitExceeded",
            "organizationSpendLimitExceeded",
        ),
        "provider_quota",
    ),
}

_CODEX_CLI_INSTALL_MESSAGE = CODEX_RUNTIME_NOT_FOUND


@dataclass(frozen=True)
class CodexStatus(HarnessStatus):
    runtime_version: str | None = None


@dataclass(frozen=True)
class _CodexPreparedTurn(HarnessPreparedTurn):
    model: str | None = None
    configured_effort: str | None = None


def _cached_window(model):
    """New threads do not have a usage notification yet. Use local CLI metadata."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        catalog = json.loads((home / "models_cache.json").read_bytes())
        for item in catalog["models"]:
            if item["slug"] == model:
                window = item.get("context_window")
                percent = item.get("effective_context_window_percent", 95)
                if (
                    isinstance(window, int)
                    and isinstance(percent, int)
                    and 0 < percent <= 100
                ):
                    return window * percent // 100
    except (KeyError, TypeError, ValueError, OSError):
        pass
    return None


async def _history_budget(client, thread, model, config, resumed, prompt):
    # 'total' accumulates every API call. Only 'last' describes the context.
    usage = client.thread_usage.get(thread, {})
    last = usage.get("last")
    used = last.get("totalTokens") if isinstance(last, dict) else None
    window = usage.get("modelContextWindow")
    configured = config.get("model_context_window")
    if (
        not window
        and not configured
        and model
        and config.get("model_provider") in (None, "openai")
    ):
        window = await run_io(_cached_window, model)
    limits = [
        n
        for n in (
            window,
            configured,
            config.get("model_auto_compact_token_limit"),
        )
        if isinstance(n, int) and n > 0
    ]
    # An older CLI may report neither the window nor the restored usage.
    # Never treat an unknown resumed thread as empty.
    fallback = max(0, 128 * 1024 - len(prompt.encode()))
    if not limits:
        return fallback
    limit = min(limits)
    if not resumed:
        return HarnessPreparedTurn.history_bytes(limit, prompt)
    if not isinstance(used, int) or used < 0:
        return min(fallback, HarnessPreparedTurn.history_bytes(limit, prompt))
    return HarnessPreparedTurn.history_bytes(limit - used, prompt)


class CodexBackend:
    """Run Codex threads through one workspace-scoped app-server."""

    def __init__(
        self,
        context: HarnessContext,
        settings: dict[str, Any] | None = None,
        *,
        client: CodexAppServerClient | None = None,
        binary: str | None = None,
    ) -> None:
        self._context = context
        self._state_dir = context.state_dir
        self._binary = (
            binary or str((settings or {}).get("binary") or "").strip() or None
        )
        self._injected_client = client is not None
        self._client = client or CodexAppServerClient(binary=self._binary)
        self._runtime_clients: dict[str, Any] = {}
        self._session_clients: dict[str, Any] = {}
        self._session_fingerprints: dict[str, str] = {}
        self._session_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._threads: dict[str, str] = {}
        self._prepared = False
        self._closed = False
        self._loaded_threads: set[tuple[int, str]] = set()
        self._accepted_turns = {}
        self._thread_contexts: dict[str, HarnessCallContext] = {}
        self._mcp_tasks: set[asyncio.Task] = set()
        self._mcp_processes: set[Any] = set()
        self._approval_tasks: dict[tuple[str, int], set[asyncio.Task]] = {}
        self._client.set_server_request_handler(self._handle_server_request)

    async def prepare(self) -> None:
        """Validate and atomically copy legacy state on the first real open."""
        async with self._session_lock:
            if self._closed:
                raise SDKError("Codex backend is closed")
            if self._prepared:
                return
            try:
                missing = object()
                payload = await self._context.storage.aread_json(
                    "codex_sessions.json",
                    missing,
                )
                if payload is missing:
                    legacy = (
                        self._context.workspace_dir
                        / "harnesses"
                        / "codex_sessions.json"
                    )
                    try:
                        raw = await run_io(legacy.read_bytes)
                    except FileNotFoundError:
                        payload = {}
                    else:
                        payload = json.loads(raw)
                        self._validate_threads(payload)
                        await self._context.storage.awrite_bytes(
                            "codex_sessions.json",
                            raw,
                        )
                self._validate_threads(payload)
            except (OSError, json.JSONDecodeError, UnicodeError) as exc:
                raise SDKError(
                    "Could not load Codex session state; restore "
                    f"codex_sessions.json or fix file permissions: {exc}",
                ) from exc
            self._threads = dict(payload)
            self._prepared = True

    @staticmethod
    def _validate_threads(payload):
        if not isinstance(payload, dict) or not all(
            isinstance(key, str) and isinstance(value, str) and key and value
            for key, value in payload.items()
        ):
            raise SDKError(
                "Codex session mapping is invalid; "
                "restore its saved JSON state",
            )

    @staticmethod
    def _session_key(context: HarnessCallContext) -> str:
        return json.dumps(
            [context.user_id, context.channel, context.session_id],
        )

    async def _claim_thread(self, context):
        key = self._session_key(context)
        if key not in self._threads and context.session_id in self._threads:
            self._threads[key] = self._threads.pop(context.session_id)
            await self._save_threads()
        return self._threads.get(key)

    async def _save_threads(self):
        try:
            await self._context.storage.awrite_json(
                "codex_sessions.json",
                self._threads,
            )
        except (OSError, UnicodeError) as exc:
            raise SDKError(
                "Could not save Codex session state; "
                f"check storage permissions: {exc}",
            ) from exc

    async def _resolution(self):
        resolve = getattr(self._client, "resolve", None)
        if resolve is not None:
            return await resolve()
        return self._client.binary_resolution

    async def status(self, context: HarnessCallContext) -> HarnessStatus:
        """Return Codex installation and local account status."""
        del context
        await self.prepare()
        resolution = await self._resolution()
        runtime_path = str(resolution.path) if resolution is not None else None
        runtime_source = resolution.source if resolution is not None else None
        if resolution is None:
            return HarnessStatus(
                available=True,
                installed=False,
                error=_CODEX_CLI_INSTALL_MESSAGE,
                runtime_path=runtime_path,
                runtime_source=runtime_source,
            )
        try:
            await self._client.start()
            result = await self._client.request(
                "account/read",
                {"refreshToken": False},
            )
            account = result.get("account") if result else None
            public_account = None
            if account:
                public_account = {
                    key: account.get(key)
                    for key in ("type", "email", "planType")
                    if key in account
                }
            return CodexStatus(
                available=True,
                installed=True,
                authenticated=bool(account),
                account=public_account,
                runtime_path=runtime_path,
                runtime_source=runtime_source,
                runtime_version=getattr(self._client, "runtime_version", None),
            )
        except CodexAppServerError as exc:
            return CodexStatus(
                available=True,
                installed=True,
                error=str(exc),
                runtime_path=runtime_path,
                runtime_source=runtime_source,
                runtime_version=getattr(self._client, "runtime_version", None),
            )

    async def start_login(
        self,
        context: HarnessCallContext,
        *,
        device_code: bool = False,
    ) -> HarnessLogin:
        """Start Codex-managed ChatGPT OAuth."""
        del context
        await self._client.start()
        login_type = "chatgptDeviceCode" if device_code else "chatgpt"
        params: dict[str, Any] = {"type": login_type}
        if not device_code:
            params.update(
                {
                    "useHostedLoginSuccessPage": True,
                    "appBrand": "codex",
                },
            )
        result = await self._client.request("account/login/start", params)
        return HarnessLogin(dict(result or {}))

    async def logout(self, context: HarnessCallContext) -> None:
        """Log out through Codex without handling credentials directly."""
        del context
        await self._client.start()
        await self._client.request("account/logout", {})

    async def preview_approval(
        self,
        context: HarnessCallContext,
    ) -> HarnessApprovalMode | None:
        """Resolve native defaults without resuming, binding or sending a turn."""
        # config/read omits defaults chosen from project trust and account
        # policy. Only the thread handshake reports the resolved permissions.
        client = CodexAppServerClient(
            binary=self._binary,
            config_overrides=(
                "features.hooks=false",
                "features.apps=false",
                "features.plugins=false",
            ),
        )
        try:
            config = await self._read_config(client, context.cwd)
            opened = await client.request(
                "thread/start",
                {
                    **self._thread_options(context.cwd, context.settings),
                    "ephemeral": True,
                    "config": {
                        "mcp_servers": {
                            name: {"enabled": False}
                            for name in config.get("mcp_servers") or {}
                        },
                    },
                },
            )
        finally:
            await client.stop()
        sandbox = (opened.get("sandbox") or {}).get("type")
        policy = opened.get("approvalPolicy")
        reviewer = opened.get("approvalsReviewer")
        if sandbox == "readOnly":
            return "read-only"
        if sandbox == "dangerFullAccess" and policy == "never":
            return "full-access"
        if sandbox == "workspaceWrite":
            if policy == "never":
                return "workspace"
            if policy == "on-request":
                if reviewer == "user":
                    return "workspace-ask"
                if reviewer in ("auto_review", "guardian_subagent"):
                    return "auto"
        return None

    async def models(
        self,
        context: HarnessCallContext,
    ) -> tuple[HarnessModel, ...]:
        """Return the complete Codex model picker catalog."""
        await self._client.start()
        return await self._read_models(self._client, context.cwd)

    async def _turn_effort(self, client, cwd, model, effort, prepared):
        """Send the level shown in the picker, without another CLI process.

        Codex does not validate a level. An omitted one keeps the level of the
        previous turn, or uses a CLI setting that the model may not support.
        """
        if not model:
            return effort
        try:
            models = await self._read_models(client, cwd, prepared)
        except CodexAppServerError:
            return effort
        for item in models:
            if item.id == model and effort not in item.reasoning_efforts:
                return item.default_reasoning_effort
        return effort

    async def _read_models(self, client, cwd, prepared=None):
        # An omitted turn effort inherits the CLI setting before the model
        # recommendation. Only expose it on models that support the level.
        if prepared:
            configured = getattr(prepared, "configured_effort", None)
        else:
            try:
                config = await self._read_config(client, cwd)
                configured = config.get("model_reasoning_effort")
            except CodexAppServerError:
                configured = None
        models: list[HarnessModel] = []
        cursor: str | None = None
        while True:
            result = await client.request(
                "model/list",
                {"cursor": cursor, "includeHidden": False},
                start_if_needed=not prepared,
            )
            for item in (result or {}).get("data", []):
                efforts = [
                    str(option.get("reasoningEffort"))
                    for option in item.get("supportedReasoningEfforts", [])
                    if option.get("reasoningEffort")
                ]
                models.append(
                    HarnessModel(
                        id=str(item.get("model") or item.get("id") or ""),
                        name=str(
                            item.get("displayName")
                            or item.get("model")
                            or item.get("id")
                            or "",
                        ),
                        description=str(item.get("description") or ""),
                        is_default=bool(item.get("isDefault")),
                        reasoning_efforts=tuple(efforts),
                        default_reasoning_effort=(
                            configured
                            if configured in efforts
                            else item.get("defaultReasoningEffort")
                        ),
                    ),
                )
            cursor = (result or {}).get("nextCursor")
            if not cursor:
                return tuple(model for model in models if model.id)

    async def discover_mcp(
        self,
        context: HarnessCallContext,
    ) -> tuple[HarnessDiscoveredMCPServer, ...]:
        """Discover Codex-owned MCP servers without exposing configuration."""
        payload = await self.external_mcp_records(context)
        return tuple(
            HarnessDiscoveredMCPServer(
                name=str(item.get("name") or ""),
                provider_id="codex",
                transport=str(
                    (item.get("transport") or {}).get("type") or "",
                ),
                enabled=bool(item.get("enabled")),
                auth_status=str(item.get("auth_status") or ""),
            )
            for item in payload
            if item.get("name")
        )

    async def external_mcp_records(
        self,
        context: HarnessCallContext,
    ) -> tuple[dict[str, Any], ...]:
        """Own the short-lived MCP process through cancellation and close."""
        task = asyncio.current_task()
        self._mcp_tasks.add(task)
        process = None
        try:
            resolution = await self._resolution()
            if resolution is None:
                raise HarnessOperationNotSupportedError(
                    _CODEX_CLI_INSTALL_MESSAGE,
                )
            spawn = asyncio.create_task(
                asyncio.create_subprocess_exec(
                    str(resolution.path),
                    "mcp",
                    "list",
                    "--json",
                    cwd=str(context.cwd),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                ),
            )
            try:
                process = await finish(spawn)
            except OSError as exc:
                raise CodexAppServerError(
                    f"Could not launch Codex MCP discovery: {exc}. "
                    "Repair the plugin or configure a valid executable.",
                ) from exc
            except asyncio.CancelledError:
                if not spawn.cancelled():
                    try:
                        process = spawn.result()
                    except Exception:
                        pass
                raise
            stdout, stderr = await process.communicate()
            if process.returncode != 0:
                detail = stderr.decode(errors="replace").strip()
                raise CodexAppServerError(
                    f"Failed to discover Codex MCP servers: {detail}",
                )
            try:
                payload = json.loads(stdout)
            except json.JSONDecodeError as exc:
                raise CodexAppServerError(
                    "Codex returned invalid MCP discovery data",
                ) from exc
            return (
                tuple(dict(item) for item in payload if isinstance(item, dict))
                if isinstance(payload, list)
                else ()
            )
        finally:
            try:
                if process is not None:
                    self._mcp_processes.add(process)
                    await finish(self._stop_mcp(process))
            finally:
                self._mcp_tasks.discard(task)

    async def _stop_mcp(self, process):
        await stop_process(process, drain=True)
        self._mcp_processes.discard(process)

    async def discover_skills(
        self,
        context: HarnessCallContext,
    ) -> tuple[HarnessDiscoveredSkill, ...]:
        """Discover Codex-owned Skills through the app-server."""
        discovered: list[HarnessDiscoveredSkill] = []
        seen: set[tuple[str, str]] = set()
        for item in await self._skill_records(context.cwd):
            name = str(item.get("name") or "")
            source = str(item.get("scope") or "")
            key = (name, source)
            if not name or key in seen:
                continue
            seen.add(key)
            discovered.append(
                HarnessDiscoveredSkill(
                    name=name,
                    description=str(item.get("description") or ""),
                    provider_id="codex",
                    source=source,
                    enabled=bool(item.get("enabled", True)),
                ),
            )
        return tuple(discovered)

    async def _skill_records(self, cwd: Path) -> list[dict[str, Any]]:
        await self._client.start()
        result = await self._client.request(
            "skills/list",
            {"cwds": [str(cwd)], "forceReload": False},
        )
        return [
            dict(item)
            for entry in (result or {}).get("data", [])
            if isinstance(entry, dict)
            for item in entry.get("skills") or []
            if isinstance(item, dict)
        ]

    async def external_skill_records(
        self,
        context: HarnessCallContext,
    ) -> tuple[dict[str, Any], ...]:
        """Return full Codex Skill records for migration."""
        records: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in await self._skill_records(context.cwd):
            path = str(item.get("path") or "")
            if not path or path in seen:
                continue
            seen.add(path)
            records.append(item)
        return tuple(records)

    async def list_external_threads(
        self,
        context: HarnessCallContext,
        *,
        limit: int = 500,
        archived: bool = False,
    ) -> tuple[dict[str, Any], ...]:
        """List pre-existing Codex threads through the app-server."""
        del context
        remaining = max(0, min(int(limit), 5000))
        cursor: str | None = None
        records: list[dict[str, Any]] = []
        while remaining:
            page_size = min(remaining, 100)
            params: dict[str, Any] = {
                "limit": page_size,
                "archived": archived,
            }
            if cursor:
                params["cursor"] = cursor
            result = await self._client.request("thread/list", params)
            page = (result or {}).get("data")
            if not isinstance(page, list):
                page = (result or {}).get("threads") or []
            added = 0
            for item in page:
                if not isinstance(item, dict):
                    continue
                records.append({**item, "archived": archived})
                added += 1
                if len(records) >= limit:
                    return tuple(records)
            remaining -= added
            cursor = str((result or {}).get("nextCursor") or "") or None
            if not cursor or not added:
                break
        return tuple(records)

    async def read_external_thread(
        self,
        context: HarnessCallContext,
        thread_id: str,
    ) -> tuple[HarnessHistoryItem, ...]:
        """Normalize one arbitrary Codex thread without resuming it."""
        del context
        result = await self._client.request(
            "thread/read",
            {"threadId": thread_id, "includeTurns": True},
        )
        history: list[HarnessHistoryItem] = []
        for turn in (result or {}).get("thread", {}).get("turns", []):
            if not isinstance(turn, dict):
                continue
            for item in turn.get("items") or []:
                if isinstance(item, dict):
                    history.extend(self._history_item(item))
        return tuple(history)

    async def history(
        self,
        context: HarnessCallContext,
    ) -> tuple[HarnessHistoryItem, ...]:
        """Read the lossy persisted Codex thread for recovery."""
        await self.prepare()
        async with self._session_lock:
            thread_id = await self._claim_thread(context)
        if not thread_id:
            return ()
        client = (
            self._session_clients.get(self._session_key(context))
            or self._client
        )
        await client.start()
        result = await client.request(
            "thread/read",
            {"threadId": thread_id, "includeTurns": True},
        )
        history: list[HarnessHistoryItem] = []
        for turn in (result or {}).get("thread", {}).get("turns", []):
            for item in turn.get("items", []):
                history.extend(self._history_item(item))
        return tuple(history)

    async def _read_bound_thread(self, client, binding, context, namespace):
        if binding.legacy:
            await self.prepare()
            async with self._session_lock:
                mapped = self._threads.get(
                    self._session_key(context),
                    self._threads.get(context.session_id),
                )
            # Upstream stored the child mapping in the chat DB at fork time.
            # Its plugin-side entry only appeared on the first ordinary send.
            if not binding.receipt or (
                mapped != binding.thread_id
                and not (mapped is None and binding.legacy_fork_parent)
            ):
                raise CodexAppServerError(
                    "The original Codex chat mapping or turn boundary is missing",
                )
        elif namespace != binding.namespace:
            raise CodexAppServerError(
                "The saved Codex thread belongs to another account or profile",
            )
        seen = await client.request(
            "thread/read",
            {"threadId": binding.thread_id, "includeTurns": True},
        )
        thread = self._check_bound_thread(seen, binding, context.cwd)
        if binding.legacy_fork_parent and (
            thread.get("forkedFromId") != binding.legacy_fork_parent
        ):
            raise CodexAppServerError(
                "The original Codex fork parent could not be verified",
            )
        return thread

    async def verify_thread(self, context, *, binding):
        """Admission check with fresh account data and no native resume or send."""
        client = CodexAppServerClient(binary=self._binary)
        try:
            await client.start()
            namespace, _ = await self._current_profile(client, context.cwd)
            await self._read_bound_thread(
                client,
                binding,
                context,
                namespace,
            )
        finally:
            await finish(client.stop())

    @asynccontextmanager
    async def prepare_turn(
        self,
        context,
        binding: HarnessThreadBinding | None,
    ):
        """Keep the process carrying this turn's MCP grant until submission ends."""
        await self.prepare()
        capabilities = (
            context.runtime_capabilities or HarnessRuntimeCapabilities()
        )
        projection = project_runtime(capabilities)
        client = CodexAppServerClient(
            binary=self._binary,
            config_overrides=projection.config_overrides,
            environment=projection.environment,
        )
        client.set_server_request_handler(
            lambda message: self._handle_server_request(
                message,
                owner=context,
            ),
        )
        try:
            await client.start()
            await client.request(
                "skills/extraRoots/set",
                {"extraRoots": list(projection.skill_roots)},
            )
            namespace, config = await self._current_profile(
                client,
                context.cwd,
            )
            options = self._thread_options(context.cwd, context.settings)
            if binding is not None:
                await self._read_bound_thread(
                    client,
                    binding,
                    context,
                    namespace,
                )
                opened = await client.request(
                    "thread/resume",
                    {"threadId": binding.thread_id, **options},
                )
                thread = self._check_bound_thread(
                    opened,
                    binding,
                    context.cwd,
                )
                if binding.legacy_fork_parent:
                    async with self._session_lock:
                        key = self._session_key(context)
                        mapped = self._threads.get(
                            key,
                            self._threads.get(context.session_id),
                        )
                        if mapped is None:
                            threads = {**self._threads, key: binding.thread_id}
                            await self._context.storage.awrite_json(
                                "codex_sessions.json",
                                threads,
                            )
                            self._threads = threads
                        elif mapped != binding.thread_id:
                            raise CodexAppServerError(
                                "The original Codex chat mapping changed",
                            )
            else:
                opened = await client.request("thread/start", options)
                thread = opened.get("thread") or {}
                if not self._same_thread(
                    thread,
                    thread.get("id"),
                    context.cwd,
                ):
                    raise CodexAppServerError(
                        "Codex did not prepare the requested worktree",
                    )
            # Verify the effective policy before sending history or user input.
            requested = self._sandbox_policy(options.get("sandbox"))
            if requested and (
                opened.get("approvalsReviewer", "user")
                != options["approvalsReviewer"]
                or opened.get("approvalPolicy", options["approvalPolicy"])
                != options["approvalPolicy"]
                or (
                    "sandbox" in opened
                    and opened["sandbox"].get("type") != requested["type"]
                )
            ):
                raise CodexAppServerError(
                    "Codex could not apply the selected permissions. "
                    "Check the CLI version and workspace policy.",
                )
            # Continuing an old local mapping does not attest its historical account.
            yield _CodexPreparedTurn(
                None if binding and binding.legacy else namespace,
                thread["id"],
                client,
                model=opened.get("model"),
                configured_effort=config.get("model_reasoning_effort"),
                handoff_budget=lambda prompt: _history_budget(
                    client,
                    thread["id"],
                    opened.get("model") or options.get("model"),
                    config,
                    binding is not None,
                    prompt,
                ),
            )
        finally:
            await finish(client.stop())

    @classmethod
    def _check_bound_thread(cls, result, binding, cwd):
        thread = (result or {}).get("thread") or {}
        if not cls._same_thread(thread, binding.thread_id, cwd):
            raise CodexAppServerError(
                "Codex thread identity or project changed",
            )
        turns = thread.get("turns")
        if not isinstance(turns, list):
            raise CodexAppServerError(
                "Codex did not confirm the thread history",
            )
        tip = turns[-1] if turns else {}
        expected = "interrupted" if binding.interrupted else "completed"
        if tip.get("id") != binding.receipt or (
            turns and tip.get("status") != expected
        ):
            raise CodexAppServerError(
                "Codex thread history no longer matches this chat",
            )
        return thread

    @staticmethod
    def _same_thread(thread, expected_id, cwd):
        reported_cwd = thread.get("cwd")
        return bool(
            expected_id
            and thread.get("id") == expected_id
            and reported_cwd
            and Path(os.path.normpath(reported_cwd))
            == Path(os.path.normpath(cwd)),
        )

    @staticmethod
    async def _read_config(client, cwd):
        result = await client.request(
            "config/read",
            {"cwd": str(cwd), "includeLayers": False},
        )
        return (result or {}).get("config") or {}

    async def _current_profile(self, client, cwd):
        account = await client.request("account/read", {"refreshToken": False})
        if account.get("requiresOpenaiAuth") and not account.get("account"):
            raise CodexAppServerError(
                "Sign in to Codex before switching to this backend",
            )
        config = await self._read_config(client, cwd)
        return (
            self._account_namespace(account.get("account") or {}, config),
            config,
        )

    @staticmethod
    def _account_namespace(account, config):
        # API-key and custom providers can omit an account identifier. In
        # that case rebuild from the archive instead of reusing another login.
        identity = account.get("accountId") or account.get("email")
        if not isinstance(identity, str) or not identity:
            return "unidentified-" + uuid4().hex
        provider = config.get("model_provider") or "openai"
        provider_config = (config.get("model_providers") or {}).get(
            provider,
        ) or {}
        profile = [
            str(os.environ.get("CODEX_HOME") or Path.home() / ".codex"),
            provider,
            provider_config.get("base_url") or config.get("openai_base_url"),
            config.get("forced_chatgpt_workspace_id"),
            account.get("type"),
            identity,
        ]
        return hashlib.sha256(
            json.dumps(profile, sort_keys=True).encode(),
        ).hexdigest()

    async def inject_history(self, context, prepared, messages):
        """Write quoted chat history into the thread as model-visible items."""
        items = [
            {
                "type": "message",
                "role": role,
                "content": [
                    {
                        "type": "input_text"
                        if role == "user"
                        else "output_text",
                        "text": text,
                    },
                ],
            }
            for role, text in messages
        ]
        try:
            await prepared.handle.request(
                "thread/inject_items",
                {"threadId": prepared.thread_id, "items": items},
                start_if_needed=False,
            )
        except CodexAppServerError as exc:
            # Some CLIs reject unknown methods while decoding the request
            # enum (-32600). Other errors may follow a partial write.
            unsupported = exc.rpc_code == -32601 or (
                exc.rpc_code == -32600
                and str(exc).startswith(
                    "Invalid request: unknown variant `thread/inject_items`,",
                )
            )
            if unsupported and prepared.handle.connected:
                return False
            raise
        return True

    # The preserved notification/turn protocol has several terminal cases.
    # pylint: disable-next=too-many-branches
    async def run_turn(
        self,
        context: HarnessCallContext,
        request: HarnessRunRequest,
    ) -> AsyncIterator[HarnessEvent]:
        """Start or resume a Codex thread and stream one turn."""
        prepared = request.prepared
        cwd, settings = context.cwd, context.settings
        if prepared:
            client, thread_id = prepared.handle, prepared.thread_id
        else:
            await self.prepare()
            client = await self._prepare_runtime(
                self._session_key(context),
                context.runtime_capabilities,
            )
            thread_id = await self._thread_for_session(
                client,
                context,
                cwd,
                settings,
            )
        self._thread_contexts[thread_id] = context
        yield self._binding_event(thread_id)
        receipt = asyncio.get_running_loop().create_future()
        self._accepted_turns[(thread_id, id(context))] = receipt
        queue = client.subscribe()
        turn_id = ""
        try:
            params = {
                "threadId": thread_id,
                "cwd": str(cwd),
                "input": self._turn_input(request.prompt, request.attachments),
            }
            if settings.get("model"):
                params["model"] = settings["model"]
            effort = await self._turn_effort(
                client,
                cwd,
                settings.get("model") or getattr(prepared, "model", None),
                settings.get("reasoning_effort"),
                prepared,
            )
            if effort:
                params["effort"] = effort
            params["summary"] = settings.get("reasoning_summary") or "auto"
            params.update(self._approval_options(settings))
            sandbox_policy = self._sandbox_policy(settings.get("sandbox"))
            if sandbox_policy:
                params["sandboxPolicy"] = sandbox_policy
            result = await client.request(
                "turn/start",
                params,
                start_if_needed=not prepared,
            )
            turn = (result or {}).get("turn") or {}
            turn_id = turn.get("id")
            # Preserve this submission's model, including the default
            # resolved by thread/start or thread/resume. Never read the picker.
            model = (
                turn.get("model")
                or settings.get("model")
                or getattr(prepared, "model", None)
            )
            if not isinstance(turn_id, str) or not turn_id:
                raise CodexAppServerError(
                    "Codex returned no native input receipt",
                )
            receipt.set_result(turn_id)
            if prepared:
                yield HarnessEvent(
                    HarnessEventKind.INPUT_ACCEPTED,
                    item_id=turn_id,
                )
            yield self._boundary_event(thread_id, turn_id)
            while True:
                message = await queue.get()
                params = message.get("params") or {}
                if params.get("threadId") != thread_id:
                    continue
                notification_turn_id = self._notification_turn_id(message)
                if prepared and message.get("method") in (
                    "turn/started",
                    "turn/completed",
                ):
                    # A prepared process serves exactly one host submission.
                    # An unrelated lifecycle cannot satisfy its receipt. Exit
                    # the owning context so it closes this process and grant.
                    native_id = (params.get("turn") or {}).get("id")
                    if notification_turn_id != turn_id or (
                        native_id is not None and native_id != turn_id
                    ):
                        raise CodexAppServerError(
                            "Codex reported a different or missing turn ID "
                            "before confirming the submitted turn. Its "
                            "outcome is unknown.",
                        )
                if turn_id and notification_turn_id not in (None, turn_id):
                    continue
                event = self._convert_notification(
                    message,
                    model=model,
                    read_only=settings.get("sandbox") == "read-only",
                )
                if event is not None:
                    yield event
                if message.get("method") == "turn/completed":
                    break
        except (asyncio.CancelledError, GeneratorExit):
            if turn_id:
                acknowledged = await finish(
                    self._interrupt_turn(client, thread_id, turn_id),
                )
                if acknowledged and request.on_interrupt:
                    request.on_interrupt(turn_id)
            raise
        finally:
            client.unsubscribe(queue)
            await finish(self._release_context(thread_id, context))

    @staticmethod
    def _turn_input(
        prompt: str,
        attachments: tuple[HarnessAttachment, ...],
    ) -> list[dict[str, Any]]:
        """Build Codex app-server user input from one QwenPaw turn."""
        result: list[dict[str, Any]] = []
        if prompt:
            result.append({"type": "text", "text": prompt})
        for attachment in attachments:
            path = str(attachment.path)
            if attachment.kind == HarnessAttachmentKind.IMAGE:
                result.append({"type": "localImage", "path": path})
                continue
            name = attachment.name or attachment.path.name
            result.append(
                {
                    "type": "text",
                    "text": f"Attached file {name}: {path}",
                },
            )
        return result

    async def run_command(
        self,
        context: HarnessCallContext,
        command: str,
        arguments: str,
    ) -> tuple[HarnessEvent, ...]:
        """Run one Codex app-server command."""
        del arguments
        await self.prepare()
        if context.managed_session:
            if command == "status":
                return await self._command_result(
                    self._client,
                    "",
                    context,
                    command,
                )
            if not context.thread_binding and command == "compact":
                raise SDKError("This chat has no Codex thread to compact")
            async with self.prepare_turn(
                context,
                context.thread_binding,
            ) as prepared:
                events = await self._command_result(
                    prepared.handle,
                    prepared.thread_id,
                    context,
                    command,
                )
                # A command can open the chat's first thread. Attest its
                # account as an ordinary turn does.
                for event in events:
                    if event.kind == HarnessEventKind.SESSION_BOUND:
                        event.data["namespace"] = prepared.namespace
                return events
        session_id = self._session_key(context)
        cwd, settings = context.cwd, context.settings
        client = await self._prepare_runtime(
            session_id,
            context.runtime_capabilities,
        )
        thread_id = await self._thread_for_session(
            client,
            context,
            cwd,
            settings,
        )
        return await self._command_result(client, thread_id, context, command)

    async def _command_result(self, client, thread_id, context, command):
        cwd, settings = context.cwd, context.settings
        if command == "compact":
            queue = client.subscribe()
            turn_id = None
            try:
                await client.request(
                    "thread/compact/start",
                    {"threadId": thread_id},
                )
                while True:
                    notification = await queue.get()
                    params = notification.get("params") or {}
                    if params.get("threadId") != thread_id:
                        continue
                    turn = params.get("turn") or {}
                    if notification.get("method") == "turn/started":
                        turn_id = turn_id or turn.get("id")
                    if notification.get("method") != "turn/completed":
                        continue
                    if not turn_id or turn.get("id") != turn_id:
                        continue
                    if turn.get("status") != "completed":
                        raise CodexAppServerError(
                            "Codex compaction did not complete",
                        )
                    return (
                        self._binding_event(thread_id),
                        self._boundary_event(thread_id, str(turn["id"])),
                        HarnessEvent(
                            kind=HarnessEventKind.TEXT_DELTA,
                            text="Codex context compacted.",
                        ),
                        HarnessEvent(kind=HarnessEventKind.COMPLETED),
                    )
            finally:
                client.unsubscribe(queue)
        elif command == "review":
            return await self._run_review(
                client,
                thread_id,
                context,
            )
        elif command == "skills":
            result = await client.request(
                "skills/list",
                {"cwds": [str(cwd)], "forceReload": False},
            )
            text = self._format_skills(result)
        elif command == "status":
            provider = await self.status(context)
            model = settings.get("model") or "default"
            connection = "connected" if provider.authenticated else "offline"
            text = f"Codex: {connection}" f"\nModel: {model}\nWorkspace: {cwd}"
        else:
            raise HarnessOperationNotSupportedError(
                f"Unsupported Codex command: " f"/{command}",
            )
        return (
            self._binding_event(thread_id),
            HarnessEvent(kind=HarnessEventKind.TEXT_DELTA, text=text),
            HarnessEvent(kind=HarnessEventKind.COMPLETED),
        )

    async def reset_session(self, context: HarnessCallContext) -> None:
        """Forget only this trusted identity's native mapping."""
        await self.prepare()
        async with self._session_lock:
            session_id = self._session_key(context)
            thread_id = (
                self._threads.get(session_id)
                if context.managed_session
                else await self._claim_thread(context)
            )
            self._threads.pop(session_id, None)
            if thread_id:
                self._loaded_threads = {
                    key for key in self._loaded_threads if key[1] != thread_id
                }
                self._thread_contexts.pop(thread_id, None)
            self._session_clients.pop(session_id, None)
            self._session_fingerprints.pop(session_id, None)
            await self._save_threads()

    async def close(self) -> None:
        """Close clients, readers, RPCs and ephemeral discovery."""
        async with self._close_lock:
            self._closed = True
            await finish(self._close())

    async def _close(self):
        approvals = {
            task for group in self._approval_tasks.values() for task in group
        }
        for task in approvals:
            task.cancel()
        if approvals:
            await asyncio.gather(*approvals, return_exceptions=True)
        tasks = [
            task
            for task in self._mcp_tasks
            if task is not asyncio.current_task()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        clients = {
            id(client): client
            for client in (self._client, *self._runtime_clients.values())
        }
        for client in clients.values():
            client.set_server_request_handler(None)
        results = await asyncio.gather(
            *(
                self._stop_mcp(process)
                for process in tuple(self._mcp_processes)
            ),
            *(client.stop() for client in clients.values()),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        self._runtime_clients.clear()
        self._session_clients.clear()
        self._session_fingerprints.clear()
        self._thread_contexts.clear()
        self._loaded_threads.clear()

    async def _thread_for_session(
        self,
        client: Any,
        context: HarnessCallContext,
        cwd: Path,
        settings: dict[str, Any],
    ) -> str:
        async with self._session_lock:
            session_id = self._session_key(context)
            thread_id = await self._claim_thread(context)
            if thread_id:
                loaded_key = (id(client), thread_id)
                if loaded_key not in self._loaded_threads:
                    await client.request(
                        "thread/resume",
                        {
                            "threadId": thread_id,
                            **self._approval_options(settings),
                        },
                    )
                    self._loaded_threads.add(loaded_key)
                    return thread_id
            if thread_id:
                return thread_id
            params = self._thread_options(cwd, settings)
            result = await client.request("thread/start", params)
            thread_id = str((result or {}).get("thread", {}).get("id", ""))
            if not thread_id:
                raise CodexAppServerError("Codex did not return a thread id")
            self._threads[session_id] = thread_id
            self._loaded_threads.add((id(client), thread_id))
            await self._save_threads()
            return thread_id

    @staticmethod
    def _approval_options(settings):
        # Leave an unconfigured session to Codex. Older Agent settings
        # specified a sandbox/policy only and used manual review.
        policy = settings.get("approval_policy")
        reviewer = settings.get("approvals_reviewer")
        if not (reviewer or policy or settings.get("sandbox")):
            return {}
        return {
            "approvalPolicy": policy or "on-request",
            "approvalsReviewer": reviewer or "user",
        }

    @classmethod
    def _thread_options(cls, cwd, settings):
        params = {"cwd": str(cwd), **cls._approval_options(settings)}
        if "approvalPolicy" in params:
            params["sandbox"] = settings.get("sandbox") or "workspace-write"
        if settings.get("model"):
            params["model"] = settings["model"]
        return params

    async def _prepare_runtime(
        self,
        session_id: str,
        capabilities: HarnessRuntimeCapabilities | None,
    ) -> Any:
        if not isinstance(capabilities, HarnessRuntimeCapabilities):
            capabilities = HarnessRuntimeCapabilities()
        projection = project_runtime(capabilities)
        fingerprint = capabilities.fingerprint
        existing = self._session_clients.get(session_id)
        if (
            existing is not None
            and self._session_fingerprints.get(session_id) == fingerprint
        ):
            await existing.start()
            return existing
        if self._injected_client:
            client = self._client
            configure = getattr(client, "configure_runtime", None)
        else:
            client = self._runtime_clients.get(fingerprint)
            configure = None
            if client is None:
                client = CodexAppServerClient(
                    binary=self._binary,
                    config_overrides=projection.config_overrides,
                    environment=projection.environment,
                )
                client.set_server_request_handler(
                    self._handle_server_request,
                )
                self._runtime_clients[fingerprint] = client
        if configure is not None:
            restarted = await configure(
                projection.config_overrides,
                projection.environment,
            )
            if restarted:
                self._loaded_threads.clear()
        await client.start()
        await client.request(
            "skills/extraRoots/set",
            {"extraRoots": list(projection.skill_roots)},
        )
        self._session_clients[session_id] = client
        self._session_fingerprints[session_id] = fingerprint
        return client

    async def _handle_server_request(
        self,
        message: dict[str, Any],
        *,
        owner=None,
    ) -> dict[str, Any]:
        method = str(message.get("method") or "")
        if method not in {
            "mcpServer/elicitation/request",
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
            "item/permissions/requestApproval",
        }:
            return {"decision": "decline"}
        params = dict(message.get("params") or {})
        context = self._thread_contexts.get(str(params.get("threadId") or ""))
        is_permissions = "permissions" in method
        mcp = method == "mcpServer/elicitation/request"
        denied = (
            {"action": "decline", "content": None, "_meta": None}
            if mcp
            else {"permissions": {}, "scope": "turn"}
            if is_permissions
            else {"decision": "decline"}
        )
        if context is None or (owner is not None and context is not owner):
            return denied
        # A read-only turn must never be upgraded by a native approval.
        if context.settings.get("sandbox") == "read-only":
            return denied
        key = (str(params.get("threadId") or ""), id(context))
        receipt = self._accepted_turns.get(key)
        if receipt is not None:
            accepted = await asyncio.shield(receipt)
            if not accepted or params.get("turnId") != accepted:
                return denied
        summary = self._mcp_approval(context, params) if mcp else None
        if mcp and (receipt is None or summary is None):
            return denied
        command = str(params.get("command") or "")
        grant_root = params.get("grantRoot")
        is_command = "commandExecution" in method
        name = (
            "Codex command"
            if is_command
            else (
                "Codex permission request"
                if is_permissions
                else "Codex file change"
            )
        )
        task = asyncio.current_task()
        self._approval_tasks.setdefault(key, set()).add(task)
        try:
            decision = await context.request_approval(
                summary
                or HarnessApprovalSummary(
                    tool_name=name,
                    title=name,
                    description=command
                    or str(params.get("reason") or "")
                    or name,
                    severity=(
                        "high"
                        if is_command or is_permissions or grant_root
                        else "medium"
                    ),
                    parameters={
                        "provider": "codex",
                        "provider_item_id": params.get("itemId"),
                        # Input for a running terminal is not a new command.
                        # Older servers name no kind and mean a command.
                        "kind": str(params.get("kind") or "command")
                        if is_command
                        else None,
                        # As given: an empty command is not an absent one.
                        "command": params.get("command"),
                        "cwd": params.get("cwd"),
                        "permissions": params.get("permissions"),
                        "network": params.get("networkApprovalContext"),
                        "grant_root": grant_root,
                        # Codex keeps granted permissions until the turn
                        # ends, and may keep a granted root for the session.
                        "scope": "session"
                        if grant_root
                        else "turn"
                        if is_permissions
                        else None,
                    },
                ),
                timeout=300,
            )
        finally:
            tasks = self._approval_tasks.get(key)
            if tasks is not None:
                tasks.discard(task)
                if not tasks:
                    self._approval_tasks.pop(key, None)
        if mcp:
            return (
                {"action": "accept", "content": {}, "_meta": None}
                if decision == "approved"
                else denied
            )
        if is_permissions:
            return {
                "permissions": (
                    dict(params.get("permissions") or {})
                    if decision == "approved"
                    else {}
                ),
                "scope": "turn",
            }
        return {"decision": "accept" if decision == "approved" else "decline"}

    @staticmethod
    def _mcp_approval(context, params):
        meta = params.get("_meta") or {}
        if (
            params.get("mode") != "form"
            or meta.get("codex_approval_kind") != "mcp_tool_call"
            or params.get("requestedSchema")
            != {"type": "object", "properties": {}}
        ):
            return None
        server_name = params.get("serverName") or ""
        match = re.fullmatch(
            r"Allow the "
            + re.escape(server_name)
            + r' MCP server to run tool "([^"]+)"\?',
            params.get("message") or "",
        )
        if not match or context.runtime_capabilities is None:
            return None
        tool = match[1]
        for server in context.runtime_capabilities.mcp_servers:
            if codex_server_name(server.name) != server_name:
                continue
            if (
                server.tools is not None and tool not in server.tools
            ) or server.tool_policies.get(
                tool,
                server.default_policy,
            ) == "deny":
                return None
            return HarnessApprovalSummary(
                tool_name=f"{server.name}.{tool}",
                title=f"Run {tool} on {server.display_name}",
                description=str(meta.get("tool_description") or tool),
                parameters={
                    "server": server.name,
                    "tool": tool,
                    "arguments": meta.get("tool_params") or {},
                },
            )
        return None

    async def _release_context(self, thread_id, context):
        receipt = self._accepted_turns.pop((thread_id, id(context)), None)
        if receipt is not None and not receipt.done():
            receipt.set_result(None)
        if self._thread_contexts.get(thread_id) is context:
            self._thread_contexts.pop(thread_id, None)
        tasks = tuple(self._approval_tasks.get((thread_id, id(context)), ()))
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_review(
        self,
        client: Any,
        thread_id: str,
        context: HarnessCallContext,
    ) -> tuple[HarnessEvent, ...]:
        queue = client.subscribe()
        review_thread_id = thread_id
        turn_id = ""
        self._thread_contexts[thread_id] = context
        try:
            result = await client.request(
                "review/start",
                {
                    "threadId": thread_id,
                    "target": {"type": "uncommittedChanges"},
                },
            )
            review_thread_id = str(
                (result or {}).get("reviewThreadId") or thread_id,
            )
            self._thread_contexts[review_thread_id] = context
            turn_id = str((result or {}).get("turn", {}).get("id") or "")
            events = [
                self._binding_event(review_thread_id),
                self._boundary_event(review_thread_id, turn_id),
            ]
            while True:
                message = await queue.get()
                params = message.get("params") or {}
                if params.get("threadId") != review_thread_id:
                    continue
                notification_turn_id = self._notification_turn_id(message)
                if turn_id and notification_turn_id not in (None, turn_id):
                    continue
                event = self._convert_notification(message)
                if event is not None:
                    events.append(event)
                if message.get("method") == "turn/completed":
                    return tuple(events)
        except asyncio.CancelledError:
            if turn_id:
                await finish(
                    self._interrupt_turn(client, review_thread_id, turn_id),
                )
            raise
        finally:
            client.unsubscribe(queue)
            for key in (thread_id, review_thread_id):
                await finish(self._release_context(key, context))

    @staticmethod
    def _sandbox_policy(value: Any) -> dict[str, Any] | None:
        policies = {
            "read-only": {"type": "readOnly"},
            "workspace-write": {"type": "workspaceWrite"},
            "danger-full-access": {"type": "dangerFullAccess"},
        }
        return policies.get(str(value or ""))

    @staticmethod
    def _format_skills(result: Any) -> str:
        entries: list[str] = []
        for group in (result or {}).get("data", []):
            for skill in group.get("skills", []):
                name = skill.get("name")
                if name:
                    entries.append(f"- {name}")
        if not entries:
            return "No Codex skills are available in this workspace."
        return "Codex skills:\n" + "\n".join(entries)

    async def bind_session(self, context, external_session_id):
        """Restore the durable identity without replaying local history."""
        await self.prepare()
        async with self._session_lock:
            key = self._session_key(context)
            if external_session_id:
                self._threads[key] = external_session_id
            else:
                self._threads.pop(key, None)
            self._threads.pop(context.session_id, None)
            await self._save_threads()

    async def turn_history(self, context, *, external_session_id):
        """Read full native turn boundaries without resuming the thread."""
        del context
        client = CodexAppServerClient(binary=self._binary)
        try:
            await client.start()
            result = await client.request(
                "thread/read",
                {"threadId": external_session_id, "includeTurns": True},
            )
            return tuple(
                (
                    turn["id"],
                    tuple(
                        entry
                        for item in turn.get("items", [])
                        for entry in self._history_item(item)
                    ),
                )
                for turn in result["thread"]["turns"]
                if turn.get("status") == "completed"
            )
        finally:
            await finish(client.stop())

    async def fork_session(
        self,
        context: HarnessCallContext,
        *,
        boundary: dict[str, Any],
    ) -> str | HarnessThreadBinding:
        """Fork native stored history through the requested Codex turn."""
        if boundary["boundary_kind"] != "turn":
            raise ValueError("invalid Codex fork boundary")
        client = CodexAppServerClient(binary=self._binary)
        try:
            await client.start()
            binding = (
                context.thread_binding if context.managed_session else None
            )
            if binding is not None:
                namespace, _ = await self._current_profile(client, context.cwd)
                if boundary["external_session_id"] != binding.thread_id:
                    raise CodexAppServerError(
                        "Cannot verify the source thread of this fork",
                    )
                thread = await self._read_bound_thread(
                    client,
                    binding,
                    context,
                    namespace,
                )
                if not any(
                    turn["id"] == boundary["boundary_id"]
                    and turn["status"] == "completed"
                    for turn in thread["turns"]
                ):
                    raise CodexAppServerError(
                        "The source thread does not contain this completed turn",
                    )
            result = await client.request(
                "thread/fork",
                {
                    "threadId": boundary["external_session_id"],
                    "lastTurnId": boundary["boundary_id"],
                    "cwd": str(context.cwd),
                },
            )
            thread_id = (result or {}).get("thread", {}).get("id")
            if not thread_id or thread_id == boundary["external_session_id"]:
                raise CodexAppServerError(
                    "Codex did not return an independent fork",
                )
            if binding is None:
                return thread_id
            forked = await client.request(
                "thread/read",
                {"threadId": thread_id, "includeTurns": True},
            )
            child = HarnessThreadBinding(
                namespace,
                thread_id,
                boundary["boundary_id"],
            )
            self._check_bound_thread(forked, child, context.cwd)
            return child
        finally:
            # Release the native writer before a runtime resumes the child.
            await finish(client.stop())

    @staticmethod
    def _binding_event(thread_id: str) -> HarnessEvent:
        return HarnessEvent(
            kind=HarnessEventKind.SESSION_BOUND,
            data={"external_session_id": thread_id},
        )

    @staticmethod
    def _boundary_event(thread_id: str, turn_id: str) -> HarnessEvent:
        if not turn_id:
            raise CodexAppServerError("Codex returned no turn id")
        return HarnessEvent(
            kind=HarnessEventKind.TURN_BOUNDARY,
            data={
                "external_session_id": thread_id,
                "boundary_kind": "turn",
                "boundary_id": turn_id,
            },
        )

    async def _interrupt_turn(
        self,
        client: Any,
        thread_id: str,
        turn_id: str,
    ) -> bool:
        try:
            await client.request(
                "turn/interrupt",
                {"threadId": thread_id, "turnId": turn_id},
            )
        except CodexAppServerError:
            return False
        return True

    @staticmethod
    def _notification_turn_id(message: dict[str, Any]) -> str | None:
        params = message.get("params") or {}
        turn_id = params.get("turnId")
        if turn_id:
            return str(turn_id)
        turn = params.get("turn") or {}
        if turn.get("id"):
            return str(turn["id"])
        return None

    @staticmethod
    # pylint: disable=too-many-branches,too-many-return-statements
    def _convert_notification(
        message: dict[str, Any],
        *,
        model: str | None = None,
        read_only: bool = False,
    ) -> HarnessEvent | None:
        method = message.get("method")
        params = message.get("params") or {}
        if method == "item/agentMessage/delta":
            return HarnessEvent(
                kind=HarnessEventKind.TEXT_DELTA,
                data={"model": model} if model else {},
                text=str(params.get("delta") or ""),
                item_id=str(params.get("itemId") or ""),
            )
        if method == "item/reasoning/textDelta":
            return HarnessEvent(
                kind=HarnessEventKind.REASONING_DELTA,
                text=str(params.get("delta") or ""),
                item_id=str(params.get("itemId") or ""),
            )
        if method == "item/reasoning/summaryTextDelta":
            return HarnessEvent(
                kind=HarnessEventKind.REASONING_DELTA,
                text=str(params.get("delta") or ""),
                item_id=str(params.get("itemId") or ""),
                data={"source": "summary"},
            )
        if method == "item/plan/delta":
            return HarnessEvent(
                kind=HarnessEventKind.REASONING_DELTA,
                text=str(params.get("delta") or ""),
                item_id=str(params.get("itemId") or ""),
                data={"source": "plan"},
            )
        progress_field = _TOOL_PROGRESS_METHODS.get(str(method))
        if progress_field:
            return HarnessEvent(
                kind=HarnessEventKind.TOOL_PROGRESS,
                text=str(params.get(progress_field) or ""),
                item_id=str(params.get("itemId") or ""),
            )
        if method == "item/started":
            item = params.get("item") or {}
            item_type = str(item.get("type") or "")
            if item_type in _TOOL_ITEM_TYPES:
                return CodexBackend._tool_event(
                    HarnessEventKind.TOOL_STARTED,
                    item,
                )
        if method == "item/completed":
            item = params.get("item") or {}
            item_type = str(item.get("type") or "")
            if item_type in _TOOL_ITEM_TYPES:
                event = CodexBackend._tool_event(
                    HarnessEventKind.TOOL_COMPLETED,
                    item,
                )
                # Use the policy of the actual turn, even after the user
                # changes the picker. A read-only turn never asks for approval.
                if read_only and item.get("status") == "declined":
                    event.data["read_only"] = True
                return event
        if method == "error" and not params.get("willRetry", False):
            return CodexBackend._error_event(params.get("error") or {})
        if method == "turn/completed":
            turn = params.get("turn") or {}
            status = turn.get("status")
            if status == "failed":
                return CodexBackend._error_event(turn.get("error") or {})
            if status in {"cancelled", "interrupted"}:
                return HarnessEvent(kind=HarnessEventKind.CANCELLED)
            if status == "completed":
                return HarnessEvent(kind=HarnessEventKind.COMPLETED)
            return HarnessEvent(
                kind=HarnessEventKind.ERROR,
                text="Codex reported an unknown turn status",
            )
        return None

    @staticmethod
    def _error_event(error: dict[str, Any]) -> HarnessEvent:
        info = error.get("codexErrorInfo")
        failure = (
            _PROVIDER_FAILURES.get(info) if isinstance(info, str) else None
        )
        return HarnessEvent(
            kind=HarnessEventKind.ERROR,
            text=str(error.get("message") or "Codex turn failed"),
            data={"failure": failure} if failure else {},
        )

    @staticmethod
    def _tool_event(
        kind: HarnessEventKind,
        item: dict[str, Any],
    ) -> HarnessEvent:
        item_type = str(item.get("type") or "tool")
        data = {
            "arguments": CodexBackend._tool_arguments(item),
            "provider_type": item_type,
            "status": item.get("status"),
            "exit_code": item.get("exitCode"),
            "duration_ms": item.get("durationMs"),
        }
        if (
            item_type == "commandExecution"
            and kind == HarnessEventKind.TOOL_COMPLETED
        ):
            data["output_evidence"] = (
                "reported"
                if isinstance(item.get("aggregatedOutput"), str)
                else "unverified"
            )
        return HarnessEvent(
            kind=kind,
            item_id=str(item.get("id") or ""),
            tool_name=CodexBackend._tool_name(item),
            text=CodexBackend._tool_output(item),
            data=data,
        )

    @staticmethod
    def _history_item(item: dict[str, Any]) -> list[HarnessHistoryItem]:
        item_type = str(item.get("type") or "")
        item_id = str(item.get("id") or "")
        if item_type == "userMessage":
            text = "\n".join(
                str(block.get("text") or "")
                for block in item.get("content", [])
                if block.get("type") == "text" and block.get("text")
            )
            return (
                [
                    HarnessHistoryItem(
                        kind=HarnessHistoryKind.USER,
                        text=text,
                        item_id=item_id,
                    ),
                ]
                if text
                else []
            )
        if item_type == "agentMessage":
            return [
                HarnessHistoryItem(
                    kind=HarnessHistoryKind.MESSAGE,
                    text=str(item.get("text") or ""),
                    item_id=item_id,
                ),
            ]
        if item_type in {"reasoning", "plan"}:
            values = (
                item.get("summary")
                or item.get("content")
                or [item.get("text")]
            )
            text = "\n".join(str(value) for value in values if value)
            return (
                [
                    HarnessHistoryItem(
                        kind=HarnessHistoryKind.REASONING,
                        text=text,
                        item_id=item_id,
                    ),
                ]
                if text
                else []
            )
        if item_type not in _TOOL_ITEM_TYPES:
            return []
        event = CodexBackend._tool_event(
            HarnessEventKind.TOOL_COMPLETED,
            item,
        )
        return [
            HarnessHistoryItem(
                kind=HarnessHistoryKind.TOOL_CALL,
                item_id=event.item_id,
                tool_name=event.tool_name,
                data={"arguments": event.data.get("arguments") or {}},
            ),
            HarnessHistoryItem(
                kind=HarnessHistoryKind.TOOL_OUTPUT,
                text=event.text,
                item_id=event.item_id,
                tool_name=event.tool_name,
                data=event.data,
            ),
        ]

    @staticmethod
    # pylint: disable=too-many-return-statements
    def _tool_name(item: dict[str, Any]) -> str:
        item_type = str(item.get("type") or "tool")
        if item_type == "commandExecution":
            return "shell"
        if item_type == "fileChange":
            return "apply_patch"
        if item_type in {"mcpToolCall", "dynamicToolCall"}:
            parts = [
                str(item.get(key) or "")
                for key in ("server", "namespace", "tool")
            ]
            return ".".join(part for part in parts if part) or item_type
        if item_type == "collabAgentToolCall":
            return f"agent.{item.get('tool') or 'collaborate'}"
        if item_type == "webSearch":
            return "web_search"
        if item_type == "imageView":
            return "view_image"
        if item_type == "imageGeneration":
            return "image_generation"
        return item_type

    @staticmethod
    # pylint: disable=too-many-return-statements
    def _tool_arguments(item: dict[str, Any]) -> dict[str, Any]:
        item_type = str(item.get("type") or "")
        if item_type == "commandExecution":
            return {
                "command": item.get("command"),
                "cwd": item.get("cwd"),
            }
        if item_type == "fileChange":
            changes = item.get("changes") or []
            return {
                "changes": [
                    {
                        "path": change.get("path"),
                        "kind": change.get("kind"),
                    }
                    for change in changes
                    if isinstance(change, dict)
                ],
            }
        if item_type in {"mcpToolCall", "dynamicToolCall"}:
            arguments = item.get("arguments")
            return (
                arguments
                if isinstance(arguments, dict)
                else {
                    "arguments": arguments,
                }
            )
        if item_type == "collabAgentToolCall":
            return {
                "prompt": item.get("prompt"),
                "receiver_thread_ids": item.get("receiverThreadIds"),
            }
        if item_type == "webSearch":
            return {"query": item.get("query")}
        if item_type == "imageView":
            return {"path": item.get("path")}
        if item_type == "imageGeneration":
            return {"prompt": item.get("revisedPrompt")}
        return {}

    @staticmethod
    def _tool_output(item: dict[str, Any]) -> str:
        item_type = str(item.get("type") or "")
        if item_type == "commandExecution":
            output = item.get("aggregatedOutput")
            return output if isinstance(output, str) else ""
        if item_type == "mcpToolCall":
            value = item.get("result") or item.get("error")
        elif item_type == "dynamicToolCall":
            value = item.get("contentItems")
        elif item_type == "fileChange":
            value = item.get("changes")
        elif item_type == "collabAgentToolCall":
            value = item.get("agentsStates")
        elif item_type == "imageGeneration":
            value = {
                "result": item.get("result"),
                "saved_path": item.get("savedPath"),
            }
        elif item_type == "imageView":
            value = {"path": item.get("path")}
        elif item_type == "webSearch":
            value = item.get("action") or {"query": item.get("query")}
        else:
            value = None
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False, default=str)


__all__ = ["CodexBackend"]
