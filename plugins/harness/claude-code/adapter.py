"""Claude Code sessions owned by the host's chat, account and worktree binding."""

import asyncio
import hashlib
import json
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from claude_agent_sdk import (
    AssistantMessage,
    CLINotFoundError,
    ClaudeAgentOptions,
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


def _provider_refusal(text):
    """Extract public identifiers from an SDK error frame for this turn."""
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
        json.dumps(identity, sort_keys=True).encode()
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
    complete = False
    pending_compact = False
    for row in get_session_messages(thread, directory=str(cwd)):
        if row.session_id != thread or row.parent_tool_use_id:
            continue
        content = row.message.get("content")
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
                == "<command-name>/compact</command-name> <command-message>compact</command-message> <command-args></command-args>"
            )
        elif row.type == "assistant":
            complete = bool(
                receipt and row.message.get("stop_reason") == "end_turn"
            )
    return receipt, complete


class ClaudeCodeBackend:
    def __init__(self, binary=None):
        self.binary = binary or None

    def _options(self, context, *, thread=None, resume=False):
        common = dict(
            cli_path=self.binary,
            cwd=context.cwd,
            setting_sources=[],
            strict_mcp_config=True,
        )
        if not thread:
            return ClaudeAgentOptions(**common, tools=[])
        policy = ClaudeToolPolicy(context)
        mode = context.settings.get("permission_mode") or "default"
        if mode not in {"default", "read-only"}:
            raise SDKError("Unsupported Claude Code permission mode")
        tools = ["Read", "Glob", "Grep"]
        if mode == "default":
            tools.extend(["Edit", "Write", "Bash"])
        return ClaudeAgentOptions(
            **common,
            session_id=None if resume else thread,
            resume=thread if resume else None,
            tools=tools,
            permission_mode="default",
            model=context.settings.get("model") or None,
            effort=context.settings.get("reasoning_effort") or None,
            system_prompt={"type": "preset", "preset": "claude_code"},
            mcp_servers=policy.config,
            env=policy.environment,
            hooks=policy.hooks,
            disallowed_tools=policy.disallowed,
            can_use_tool=policy.can_use_tool,
            extra_args={"replay-user-messages": None},
        )

    async def _info(self, context):
        async with ClaudeSDKClient(options=self._options(context)) as client:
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
            info = await self._info(context)
        except CLINotFoundError:
            return HarnessStatus()

        path = self.binary
        source = "configured" if path else "auto"
        if not path:
            # The pinned SDK prefers its packaged executable. If it used a
            # different installation, its public API does not expose the path.
            name = "claude.exe" if os.name == "nt" else "claude"
            bundled = files("claude_agent_sdk").joinpath("_bundled", name)
            if bundled.is_file():
                path, source = str(bundled), "bundled"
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
        options = replace(
            self._options(context), model=context.settings.get("model") or None
        )
        async with ClaudeSDKClient(options=options) as client:
            info = await client.get_server_info() or {}
            try:
                # Pinned Python SDK 0.2.189 exposes get_settings on the CLI
                # control channel, but has no public method for this request.
                settings = await client._query._send_control_request(
                    {"subtype": "get_settings"}, timeout=3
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
                )
            )
        return tuple(models)

    async def verify_thread(self, context, *, binding):
        if _namespace(await self._info(context)) != binding.namespace:
            raise SDKError(
                "The Claude Code account does not match the saved thread"
            )
        transcript = await asyncio.to_thread(_transcript, binding, context.cwd)
        if (
            transcript is None
            or transcript[0] != binding.receipt
            or (transcript[0] and not transcript[1])
        ):
            raise SDKError(
                "The Claude Code project or branch no longer matches this chat"
            )
        return transcript

    @asynccontextmanager
    async def prepare_turn(self, context, binding):
        resume = binding is not None
        transcript = (
            await self.verify_thread(context, binding=binding)
            if resume
            else None
        )
        thread = binding.thread_id if resume else str(uuid4())
        options = self._options(context, thread=thread, resume=resume)
        async with ClaudeSDKClient(options=options) as client:
            namespace = _namespace(await client.get_server_info() or {})
            if resume and namespace != binding.namespace:
                raise SDKError(
                    "Claude Code account changed while opening the session"
                )
            receipt, complete = transcript or (None, False)
            yield HarnessPreparedTurn(
                namespace or "unidentified-" + uuid4().hex,
                thread,
                client,
                verified_receipt=receipt,
                verified_complete=complete,
            )

    async def run_turn(self, context, request):
        async with self.prepare_turn(
            context, context.thread_binding
        ) as prepared:
            async for event in self.run_prepared(context, prepared, request):
                yield event

    def run_prepared(self, context, prepared, request):
        return self._submit(prepared, request, compact=False)

    async def _submit(self, prepared, request, *, compact):
        if request.attachments:
            raise HarnessOperationNotSupportedError(
                "Claude Code attachment transport is unavailable"
            )
        receipt = request.delivery_id or str(uuid4())
        thread = prepared.thread_id

        async def user_input():
            yield {
                "type": "user",
                "session_id": thread,
                "uuid": receipt,
                "message": {"role": "user", "content": request.prompt},
                "parent_tool_use_id": None,
            }

        client = prepared.handle
        await client.query(user_input())
        accepted = initialized = saw_text = boundary = False
        refusal = None
        tool_names = {}
        async for message in client.receive_response():
            if isinstance(message, SystemMessage):
                if message.subtype == "init":
                    if message.data.get("session_id") != thread:
                        raise SDKError(
                            "Claude Code initialized a different session"
                        )
                    initialized = True
                elif (
                    message.subtype == "compact_boundary"
                    and message.data.get("session_id") == thread
                ):
                    boundary = True
                continue
            if getattr(message, "parent_tool_use_id", None):
                continue
            native_session = getattr(message, "session_id", None)
            if native_session and native_session != thread:
                raise SDKError("Claude Code returned a different session")
            correlated = receipt == getattr(
                message, "user_message_uuid", None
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
                        "Claude Code did not confirm this input's terminal result"
                    )
                if message.terminal_reason in {
                    "aborted_streaming",
                    "aborted_tools",
                }:
                    yield HarnessEvent(Kind.CANCELLED)
                elif message.is_error:
                    details = {"terminal": True}
                    if (
                        refusal is None
                        and message.api_error_status
                        and message.result
                    ):
                        refusal = _provider_refusal(message.result)
                    if refusal:
                        details["error"] = refusal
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
                        "Claude Code returned an unconfirmed terminal state"
                    )
                elif compact and not boundary:
                    raise SDKError(
                        "Claude Code did not report a compaction boundary"
                    )
                else:
                    if message.result and not saw_text and not compact:
                        yield HarnessEvent(
                            Kind.TEXT_DELTA, text=message.result
                        )
                    yield HarnessEvent(
                        Kind.TURN_BOUNDARY,
                        data={
                            "external_session_id": thread,
                            "boundary_kind": "turn",
                            "boundary_id": receipt,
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
                    # A later SDK reply may have recovered from this error.
                    refusal = None
                for block in message.content:
                    if isinstance(block, TextBlock) and block.text:
                        if message.error and current_reply:
                            refusal = _provider_refusal(block.text) or refusal
                        saw_text = True
                        yield HarnessEvent(Kind.TEXT_DELTA, text=block.text)
                    elif isinstance(block, ToolUseBlock):
                        tool_names[block.id] = block.name
                        yield HarnessEvent(
                            Kind.TOOL_STARTED,
                            item_id=block.id,
                            tool_name=block.name,
                            data={"arguments": block.input},
                        )
            elif isinstance(message, UserMessage) and isinstance(
                message.content, list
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
                        yield HarnessEvent(
                            Kind.TOOL_COMPLETED,
                            item_id=block.tool_use_id,
                            tool_name=tool_names.pop(block.tool_use_id),
                            text=output,
                            data={"is_error": bool(block.is_error)},
                        )
        raise SDKError("Claude Code disconnected before confirming completion")

    async def run_command(self, context, command, arguments):
        if command != "compact" or arguments or not context.thread_binding:
            raise HarnessOperationNotSupportedError(
                "Open a Claude Code session before running /compact"
            )
        binding = context.thread_binding
        async with self.prepare_turn(context, binding) as prepared:
            if (prepared.namespace, prepared.thread_id) != (
                binding.namespace,
                binding.thread_id,
            ):
                raise SDKError(
                    "The original Claude Code session cannot be compacted"
                )
            boundary = None
            async for event in self._submit(
                prepared, HarnessRunRequest("/compact"), compact=True
            ):
                if event.kind == Kind.TURN_BOUNDARY:
                    boundary = event
                if event.kind == Kind.COMPLETED:
                    if boundary is None:
                        raise SDKError(
                            "Claude Code did not confirm its compacted turn"
                        )
                    return (
                        HarnessEvent(
                            Kind.TEXT_DELTA,
                            text="Claude Code context compacted.",
                        ),
                        boundary,
                        event,
                    )
                if event.kind in {Kind.ERROR, Kind.CANCELLED}:
                    return (event,)
        raise SDKError("Claude Code compaction was not confirmed")

    async def history(self, context):
        # The host's session snapshot is the public display history.
        return ()

    async def reset_session(self, context):
        # Rotating the host generation makes the old native binding unreachable.
        pass

    async def close(self):
        # Each prepared context owns and closes its SDK subprocess.
        pass
