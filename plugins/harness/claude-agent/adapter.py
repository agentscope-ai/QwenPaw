# -*- coding: utf-8 -*-
"""Claude Agent sessions owned by the host's chat, account and worktree binding."""

import asyncio
import hashlib
import json
import os
import re
from contextlib import aclosing, asynccontextmanager, nullcontext, suppress
from dataclasses import dataclass, field, replace
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from claude_agent_sdk import (
    AssistantMessage,
    CLINotFoundError,
    ClaudeAgentOptions,
    ClaudeSDKError,
    ClaudeSDKClient,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    get_session_info,
    get_session_messages,
)
from qwenpaw.plugins import SDKError
from qwenpaw.plugins.harnesses import (
    HarnessEvent,
    HarnessEventKind as Kind,
    HarnessModel,
    HarnessOperationNotSupportedError,
    HarnessPreparedTurn,
    HarnessRunRequest,
    HarnessStatus,
)

from .projection import ClaudeToolPolicy


def _provider_error(text, *, rate_limited=False):
    """Extract public identifiers from an SDK error frame for this turn."""
    if (
        rate_limited
        and text.startswith("You've hit your ")
        and " limit" in text
    ):
        details = {"code": "harness_provider_quota"}
        _, _, reset = text.partition(" · resets ")
        if reset:
            details["reset_at"] = reset.strip()
        return details
    if not text.startswith("API Error:") or "safeguards flagged" not in text:
        return None
    details = {"code": "harness_provider_refusal"}
    if re.search(r"(?m)^Details: `?\[reasoning_extraction\]`?\s*$", text):
        details["reason"] = "reasoning_extraction"
    request = re.search(r"(?m)^Request ID: (req_[A-Za-z0-9]{1,96})\s*$", text)
    if request:
        details["request_id"] = request[1]
    return details


@dataclass(frozen=True)
class ClaudeModel(HarnessModel):
    # Old chats may have saved the CLI's dynamic "default" selection.
    alias_for: str | None = None


def _namespace(info):
    account = info.get("account") or {}
    if not account.get("email"):
        return None
    identity = [
        account["email"],
        account.get("organization"),
        account.get("apiProvider"),
        os.environ.get("ANTHROPIC_BASE_URL"),
        os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude"),
    ]
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True).encode(),
    ).hexdigest()


def _transcript(binding, cwd):
    """Read only the current main branch of the exact native transcript."""
    thread = binding.thread_id
    info = get_session_info(thread, directory=str(cwd))
    if (
        not info
        or info.session_id != thread
        or not info.cwd
        or Path(info.cwd).resolve() != cwd.resolve()
    ):
        return None
    receipt = None
    by_reply = (getattr(binding, "receipt", None) or "").startswith("reply:")
    complete = False
    pending_compact = False
    rows = get_session_messages(thread, directory=str(cwd))
    if getattr(binding, "interrupted", False):
        # The SDK exposes the CLI's interruption marker as a synthetic user
        # turn. Require the exact leaf AND the input UUID we interrupted.
        if not rows or not binding.receipt:
            return None
        tip = rows[-1]
        if (
            tip.session_id != thread
            or tip.parent_tool_use_id
            or tip.type != "user"
            or tip.message.get("content")
            not in (
                [{"type": "text", "text": "[Request interrupted by user]"}],
                [
                    {
                        "type": "text",
                        "text": "[Request interrupted by user for tool use]",
                    },
                ],
            )
        ):
            return None
        rows = rows[:-1]
    for row in rows:
        if row.session_id != thread or row.parent_tool_use_id:
            continue
        content = row.message.get("content")
        if by_reply:
            # A native auto-compact may have removed the original input.
            # Only the completed assistant leaf, never a summary, can match.
            receipt = f"reply:{row.uuid}" if row.type == "assistant" else None
            complete = bool(
                receipt and row.message.get("stop_reason") == "end_turn",
            )
            continue
        if (
            pending_compact
            and row.type == "user"
            and isinstance(content, str)
            and content.strip()
            == "<local-command-stdout>Compacted </local-command-stdout>"
        ):
            # The SDK stores /compact's local completion as a second user row
            # without an assistant end_turn. Retain the command UUID that the
            # live adapter already witnessed at compact_boundary and success.
            complete = True
            pending_compact = False
            continue
        pending_compact = False
        if row.type == "user" and (
            isinstance(content, str)
            or isinstance(content, list)
            and any(block.get("type") == "text" for block in content)
        ):
            receipt = row.uuid
            complete = False
            pending_compact = (
                receipt == getattr(binding, "receipt", None)
                and isinstance(content, str)
                and " ".join(content.split())
                == (
                    "<command-name>/compact</command-name> "
                    "<command-message>compact</command-message> "
                    "<command-args></command-args>"
                )
            )
        elif row.type == "assistant":
            complete = bool(
                receipt and row.message.get("stop_reason") == "end_turn",
            )
    if getattr(binding, "interrupted", False):
        if complete or receipt != binding.receipt:
            return None
        return receipt, True
    return receipt, complete


def _install_dirs():
    home = Path.home()
    yield home / ".local/bin"
    if os.name != "nt":
        yield Path("/usr/local/bin")
        yield Path("/opt/homebrew/bin")
        yield Path("/usr/bin")
        yield home / ".npm-global/bin"
        yield home / ".yarn/bin"
        yield home / "node_modules/.bin"
        yield home / ".claude/local"


def _resolve_cli(binary):
    """Use one executable for the SDK and the CLI login probe."""
    if binary:
        return binary, "configured"

    # Don't search the working directory or launch Windows shell wrappers.
    name = "claude.exe" if os.name == "nt" else "claude"
    for source, dirs in (
        ("path", map(Path, os.get_exec_path())),
        ("standalone", _install_dirs()),
    ):
        for directory in dirs:
            candidate = directory / name
            if (
                candidate.is_absolute()
                and candidate.is_file()
                and os.access(candidate, os.X_OK)
            ):
                return str(candidate), source

    bundled = files("claude_agent_sdk").joinpath("_bundled", name)
    if bundled.is_file() and os.access(str(bundled), os.X_OK):
        return str(bundled), "bundled"
    raise CLINotFoundError()


async def _history_budget(client, prompt):
    """Estimate safe inline bytes on the prepared, possibly resumed CLI."""
    try:
        usage = await asyncio.wait_for(client.get_context_usage(), timeout=10)
        limit, used = usage["maxTokens"], usage["totalTokens"]
        threshold = usage.get("autoCompactThreshold")
        if usage.get("isAutoCompactEnabled") and isinstance(threshold, int):
            limit = min(limit, threshold)
        available = limit - used
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
        ClaudeSDKError,
        OSError,
        asyncio.TimeoutError,
    ):
        # Older CLIs may not implement the control request. Preserve the
        # previous conservative limit without discarding older dialogue.
        return max(0, 128 * 1024 - len(prompt.encode()) - 4096)
    return HarnessPreparedTurn.history_bytes(available, prompt)


# Leave time for SDK shutdown within the host's stream cleanup budget.
_INTERRUPT_TIMEOUT = 1.0


async def _query(client, prompt, receipt, on_interrupt):
    """Interrupt the live CLI before disconnecting on stop or early close."""
    finished = False
    try:
        await client.query(prompt)
        async for message in client.receive_response():
            finished = isinstance(message, ResultMessage)
            yield message
    except (asyncio.CancelledError, GeneratorExit):
        if not finished:
            # A disconnected or stalled CLI must not replace the cancellation.
            with suppress(Exception):
                await asyncio.wait_for(client.interrupt(), _INTERRUPT_TIMEOUT)
                if on_interrupt:
                    on_interrupt(receipt)
        raise


def _user_content(request):
    if not request.history:
        return request.prompt
    if request.history_path is not None:
        history = {"type": "text", "text": request.history}
    else:
        history = {
            "type": "document",
            "title": "本聊天此前的公开问答",
            "source": {
                "type": "text",
                "media_type": "text/plain",
                "data": request.history,
            },
        }
    return [history, {"type": "text", "text": request.prompt}]


@dataclass(frozen=True, kw_only=True)
class _ClaudeTurn(HarnessPreparedTurn):
    policy: ClaudeToolPolicy = field(repr=False, compare=False)


class ClaudeAgentBackend:
    def __init__(self, binary=None):
        self.binary = binary or None

    def _options(
        self,
        context,
        cli_path,
        *,
        thread=None,
        resume=False,
        policy=None,
    ):
        common = dict(
            cli_path=cli_path,
            # Image tool results can include the same base64 payload twice
            # in one SDK event. Bound the frame without rejecting screenshots.
            max_buffer_size=16 * 1024 * 1024,
            cwd=context.cwd,
            setting_sources=[],
            strict_mcp_config=True,
        )
        if not thread:
            return ClaudeAgentOptions(**common, tools=[])
        policy = policy or ClaudeToolPolicy(context)
        mode = context.settings.get("permission_mode") or "default"
        if mode not in {
            "default",
            "read-only",
            "acceptEdits",
            "auto",
            "bypassPermissions",
        }:
            raise SDKError("Unsupported Claude Agent permission mode")
        tools = ["Read", "Glob", "Grep"]
        if mode != "read-only":
            tools.extend(["Edit", "Write", "Bash"])
        return ClaudeAgentOptions(
            **common,
            session_id=None if resume else thread,
            resume=thread if resume else None,
            tools=tools,
            permission_mode="default" if mode == "read-only" else mode,
            model=context.settings.get("model") or None,
            effort=context.settings.get("reasoning_effort") or None,
            system_prompt={"type": "preset", "preset": "claude_code"},
            mcp_servers=policy.config,
            env=policy.environment,
            hooks=policy.hooks,
            disallowed_tools=policy.disallowed,
            # In full access the SDK skips this callback. PreToolUse hooks
            # above still enforce the host's MCP and private history policy.
            can_use_tool=None
            if mode == "bypassPermissions"
            else policy.can_use_tool,
            extra_args={"replay-user-messages": None},
        )

    async def _info(self, context, cli_path):
        options = self._options(context, cli_path)
        async with ClaudeSDKClient(options=options) as client:
            return await client.get_server_info() or {}

    async def _login_status(self, path):
        if not path:
            return {}
        try:
            process = await asyncio.create_subprocess_exec(
                path,
                "auth",
                "status",
                "--json",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                output, _ = await asyncio.wait_for(process.communicate(), 8)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            result = json.loads(output)
            return result if isinstance(result, dict) else {}
        except (OSError, ValueError, asyncio.TimeoutError):
            return {}

    async def status(self, context):
        try:
            path, source = await asyncio.to_thread(_resolve_cli, self.binary)
            info = await self._info(context, path)
        except CLINotFoundError:
            return HarnessStatus()

        account = info.get("account") or {}
        email = account.get("email")
        identity = {"email": email} if email else None
        known = True
        authenticated = bool(email)
        if not email:
            status = await self._login_status(path)
            known = isinstance(status.get("loggedIn"), bool)
            authenticated = status.get("loggedIn") is True
            if authenticated and status.get("authMethod") == "api_key":
                identity = {"type": "apiKey"}
        return HarnessStatus(
            installed=True,
            authenticated=authenticated,
            account=identity,
            error=None if known else "Unable to confirm CLI login status",
            available=bool(info),
            runtime_path=path,
            runtime_source=source,
            # Older SDK hosts can still display the authenticated flag.
            **(
                {"requires_authentication": True}
                if hasattr(HarnessStatus, "requires_authentication")
                else {}
            ),
        )

    async def models(self, context):
        # Inspect the selected model without applying a chat's effort override.
        # The discovery client is separate from any live conversation.
        path, _ = await asyncio.to_thread(_resolve_cli, self.binary)
        options = replace(
            self._options(context, path),
            model=context.settings.get("model") or None,
        )
        async with ClaudeSDKClient(options=options) as client:
            info = await client.get_server_info() or {}
            try:
                # Pinned Python SDK 0.2.189 exposes get_settings on the CLI
                # control channel, but has no public method for this request.
                settings = await client._query._send_control_request(
                    {"subtype": "get_settings"},
                    timeout=3,
                )
                applied = settings.get("applied") or {}
            except Exception:
                # Older custom CLIs can still list models and selectable levels.
                applied = {}
        rows = [m for m in info.get("models", ()) if m.get("value")]
        models = []
        for row in rows:
            is_default = row["value"] == "default"
            resolved = row.get("resolvedModel")
            target = None
            if is_default and resolved:
                target = next(
                    (
                        m
                        for m in rows
                        if m["value"] != "default"
                        and (m.get("resolvedModel") or m["value"]) == resolved
                    ),
                    None,
                )
            name = (target or {}).get("displayName") or (
                resolved if is_default else None
            )
            capabilities = target or row
            levels = capabilities.get("supportedEffortLevels") or ()
            models.append(
                ClaudeModel(
                    id=row["value"],
                    name=name or row.get("displayName") or row["value"],
                    description=row.get("description") or "",
                    is_default=is_default,
                    alias_for=target["value"] if target else None,
                    reasoning_efforts=tuple(levels)
                    if capabilities.get("supportsEffort") is not False
                    else (),
                    default_reasoning_effort=(
                        applied["effort"]
                        if applied.get("model") == (resolved or row["value"])
                        and applied.get("effort") in levels
                        and capabilities.get("supportsEffort") is not False
                        else None
                    ),
                ),
            )
        return tuple(models)

    async def _verify_account(self, context, binding, path):
        if _namespace(await self._info(context, path)) != binding.namespace:
            raise SDKError(
                "The Claude Agent account does not match the saved thread",
            )

    async def verify_thread(self, context, *, binding):
        path, _ = await asyncio.to_thread(_resolve_cli, self.binary)
        await self._verify_account(context, binding, path)
        return await self._verify_transcript(context, binding)

    @staticmethod
    async def _verify_transcript(context, binding):
        transcript = await asyncio.to_thread(_transcript, binding, context.cwd)
        if (
            transcript is None
            or transcript[0] != binding.receipt
            or (transcript[0] and not transcript[1])
        ):
            raise SDKError(
                "The Claude Agent project or branch no longer matches this chat",
            )
        return transcript

    @asynccontextmanager
    async def prepare_turn(self, context, binding):
        path, _ = await asyncio.to_thread(_resolve_cli, self.binary)
        resume = binding is not None
        if resume:
            # Opening a resumed CLI may append transcript metadata before
            # query(). Check ownership before opening and on the actual client.
            await self._verify_transcript(context, binding)
            await self._verify_account(context, binding, path)
        thread = binding.thread_id if resume else str(uuid4())
        policy = ClaudeToolPolicy(
            context,
            history_files=binding.history_files if binding else None,
        )
        options = self._options(
            context,
            path,
            thread=thread,
            resume=resume,
            policy=policy,
        )
        async with ClaudeSDKClient(options=options) as client:
            namespace = _namespace(await client.get_server_info() or {})
            if resume and namespace != binding.namespace:
                raise SDKError(
                    "Claude Agent account changed while opening the session",
                )
            yield _ClaudeTurn(
                namespace or "unidentified-" + uuid4().hex,
                thread,
                client,
                handoff_budget=lambda prompt: _history_budget(client, prompt),
                policy=policy,
            )

    async def run_turn(self, context, request):
        target = (
            nullcontext(request.prepared)
            if request.prepared is not None
            else self.prepare_turn(context, context.thread_binding)
        )
        async with target as prepared:
            async with aclosing(
                self._submit(prepared, request, compact=False),
            ) as events:
                async for event in events:
                    yield event

    async def _submit(self, prepared, request, *, compact):
        if request.attachments:
            raise HarnessOperationNotSupportedError(
                "Claude Agent attachment transport is unavailable",
            )
        if request.history_path is not None:
            prepared.policy.bind_history(request.history_path)
        receipt = str(uuid4())
        thread = prepared.thread_id

        async def user_input():
            yield {
                "type": "user",
                "session_id": thread,
                "uuid": receipt,
                "message": {"role": "user", "content": _user_content(request)},
                "parent_tool_use_id": None,
            }

        response = _query(
            prepared.handle,
            user_input(),
            receipt,
            request.on_interrupt,
        )
        async with (
            aclosing(response) as messages,
            aclosing(
                self._events(prepared, messages, receipt, compact),
            ) as events,
        ):
            async for event in events:
                yield event

    @staticmethod
    async def _events(prepared, messages, receipt, compact):
        thread = prepared.thread_id
        accepted = initialized = saw_text = boundary = False
        provider_error = None
        reply_uuid = None
        tool_names = {}
        async for message in messages:
            if isinstance(message, SystemMessage):
                if message.subtype == "init":
                    if message.data.get("session_id") != thread:
                        raise SDKError(
                            "Claude Agent initialized a different session",
                        )
                    initialized = True
                elif (
                    message.subtype == "compact_boundary"
                    and message.data.get("session_id") == thread
                ):
                    boundary = True
                    reply_uuid = None
                continue
            if getattr(message, "parent_tool_use_id", None):
                continue
            native_session = getattr(message, "session_id", None)
            if native_session and native_session != thread:
                raise SDKError("Claude Agent returned a different session")
            correlated = receipt == getattr(
                message,
                "user_message_uuid",
                None,
            ) or receipt in (
                getattr(message, "user_message_uuids", None) or ()
            )
            if (
                initialized
                and not accepted
                and (
                    correlated
                    or isinstance(message, UserMessage)
                    and message.uuid == receipt
                )
            ):
                accepted = True
                yield HarnessEvent(Kind.INPUT_ACCEPTED, item_id=receipt)
            if isinstance(message, ResultMessage):
                if not initialized or not correlated or not accepted:
                    raise SDKError(
                        "Claude Agent did not confirm this input's terminal result",
                    )
                if message.terminal_reason in {
                    "aborted_streaming",
                    "aborted_tools",
                }:
                    yield HarnessEvent(Kind.CANCELLED)
                elif message.is_error:
                    details = {"terminal": True}
                    if (
                        provider_error is None
                        and message.api_error_status
                        and message.result
                    ):
                        provider_error = _provider_error(
                            message.result,
                            rate_limited=message.api_error_status == 429,
                        )
                    if provider_error:
                        details["error"] = provider_error
                    yield HarnessEvent(
                        Kind.ERROR,
                        text=message.result or message.subtype,
                        data=details,
                    )
                elif (
                    message.subtype != "success"
                    or message.deferred_tool_use is not None
                ):
                    raise SDKError(
                        "Claude Agent returned an unconfirmed terminal state",
                    )
                elif compact and not boundary:
                    raise SDKError(
                        "Claude Agent did not report a compaction boundary",
                    )
                else:
                    if message.result and not saw_text and not compact:
                        yield HarnessEvent(
                            Kind.TEXT_DELTA,
                            text=message.result,
                        )
                    yield HarnessEvent(
                        Kind.TURN_BOUNDARY,
                        data={
                            "external_session_id": thread,
                            "boundary_kind": "turn",
                            "boundary_id": (
                                f"reply:{reply_uuid}"
                                if boundary
                                and not compact
                                and reply_uuid
                                and message.stop_reason == "end_turn"
                                else receipt
                            ),
                        },
                    )
                    yield HarnessEvent(Kind.COMPLETED)
                return
            if not accepted or compact:
                continue
            if isinstance(message, AssistantMessage):
                has_receipt = (
                    message.user_message_uuid or message.user_message_uuids
                )
                current_reply = correlated or not has_receipt
                if current_reply:
                    reply_uuid = message.uuid
                    # A later SDK reply may have recovered from this error.
                    provider_error = None
                for block in message.content:
                    if isinstance(block, TextBlock) and block.text:
                        if message.error:
                            # Synthetic notices belong to the terminal error,
                            # never to the assistant's text or model metadata.
                            notice = _provider_error(
                                block.text,
                                rate_limited=message.error == "rate_limit",
                            )
                            if notice:
                                if current_reply:
                                    provider_error = notice
                                continue
                        saw_text = True
                        yield HarnessEvent(
                            Kind.TEXT_DELTA,
                            text=block.text,
                            data={"model": message.model},
                        )
                    elif isinstance(block, ToolUseBlock):
                        # Keep this read visible without publishing a second
                        # copy of the dialogue or its private storage path.
                        archive = prepared.policy.targets_history(
                            block.name,
                            block.input,
                        )
                        tool_names[block.id] = (block.name, archive)
                        yield HarnessEvent(
                            Kind.TOOL_STARTED,
                            item_id=block.id,
                            tool_name=block.name,
                            data={
                                "arguments": (
                                    {"source": "chat history"}
                                    if archive
                                    else block.input
                                ),
                            },
                        )
            elif isinstance(message, UserMessage) and isinstance(
                message.content,
                list,
            ):
                for block in message.content:
                    if (
                        isinstance(block, ToolResultBlock)
                        and block.tool_use_id in tool_names
                    ):
                        output = (
                            block.content
                            if isinstance(block.content, str)
                            else json.dumps(block.content, ensure_ascii=False)
                        )
                        name, archive = tool_names.pop(block.tool_use_id)
                        yield HarnessEvent(
                            Kind.TOOL_COMPLETED,
                            item_id=block.tool_use_id,
                            tool_name=name,
                            text="(chat history)" if archive else output,
                            data={"is_error": bool(block.is_error)},
                        )
        raise SDKError(
            "Claude Agent disconnected before confirming completion",
        )

    async def run_command(self, context, command, arguments):
        if command != "compact" or arguments or not context.thread_binding:
            raise HarnessOperationNotSupportedError(
                "Open a Claude Agent session before running /compact",
            )
        binding = context.thread_binding
        async with self.prepare_turn(context, binding) as prepared:
            if (prepared.namespace, prepared.thread_id) != (
                binding.namespace,
                binding.thread_id,
            ):
                raise SDKError(
                    "The original Claude Agent session cannot be compacted",
                )
            boundary = None
            async for event in self._submit(
                prepared,
                HarnessRunRequest("/compact"),
                compact=True,
            ):
                if event.kind == Kind.TURN_BOUNDARY:
                    boundary = event
                if event.kind == Kind.COMPLETED:
                    if boundary is None:
                        raise SDKError(
                            "Claude Agent did not confirm its compacted turn",
                        )
                    return (
                        HarnessEvent(
                            Kind.TEXT_DELTA,
                            text="Claude Agent context compacted.",
                        ),
                        boundary,
                        event,
                    )
                if event.kind in {Kind.ERROR, Kind.CANCELLED}:
                    return (event,)
        raise SDKError("Claude Agent compaction was not confirmed")

    async def history(self, context):
        # The host's session snapshot is the public display history.
        return ()

    async def reset_session(self, context):
        # Rotating the host generation makes the old native binding unreachable.
        pass

    async def close(self):
        # Each prepared context owns and closes its SDK subprocess.
        pass
