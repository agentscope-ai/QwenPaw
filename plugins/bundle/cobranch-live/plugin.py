# -*- coding: utf-8 -*-
"""Report console work status and sync explicitly public conversations."""

import asyncio
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
import re
from urllib.error import HTTPError

from .cobranch_cli import pairing, transcript, work
from .cobranch_cli.main import Client
from .cobranch_cli.workspace import workspace_profile
from qwenpaw.plugins.events import EventSubscription, RunEvent
from qwenpaw.plugins.hooks import (
    ContextInjection,
    HookPhase,
    HookResult,
    HookSpec,
)
from qwenpaw.plugins.messages import ContentBlock, Message
from qwenpaw.plugins.tools import ToolResult, ToolSpec


LOG = logging.getLogger(__name__)
INVITE = re.compile(
    r"^CoBranch Live ([A-Za-z0-9_-]+) (cb_(?:live|work)_[A-Za-z0-9_-]{1,56})[ \t]*$",
    re.M,
)
RUN_EVENTS = (
    "run.started",
    "run.updated",
    "run.completed",
    "run.cancelled",
    "run.failed",
)
FINISH = "/cobranch-finish"
REPORT_RETRY_SECONDS = 1
REPORT_MAX_RETRY_SECONDS = 30


def workspace_profiles(config=None):
    raw = os.environ.get("COBRANCH_QWENPAW_PROFILES")
    if raw:
        try:
            config = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError(
                "Invalid COBRANCH_QWENPAW_PROFILES JSON.",
            ) from error
    elif not config or os.environ.get("COBRANCH_QWENPAW_WORKSPACE"):
        workspace = os.environ.get("COBRANCH_QWENPAW_WORKSPACE")
        profile = (
            os.environ.get("COBRANCH_CONFIG_DIR") or Path.home() / ".cobranch"
        )
        return (
            {
                workspace: workspace_profile(
                    workspace,
                    Path(profile),
                    register=True,
                ),
            }
            if workspace
            else {}
        )

    error = "COBRANCH_QWENPAW_PROFILES must map workspace IDs to distinct CLI profile directories."
    if not isinstance(config, dict) or any(
        not workspace.strip() or not isinstance(path, str) or not path.strip()
        for workspace, path in config.items()
    ):
        raise ValueError(error)
    profiles = {
        workspace: Path(path).expanduser().resolve()
        for workspace, path in config.items()
    }
    if len(set(profiles.values())) != len(profiles):
        raise ValueError(error)
    pinned = {
        workspace: workspace_profile(workspace, path, register=True)
        for workspace, path in profiles.items()
    }
    if len(set(pinned.values())) != len(pinned):
        raise ValueError(error)
    return pinned


def digest(value):
    return sha256(value.encode()).hexdigest()


def visible_text(blocks):
    return "\n".join(
        block.text
        for block in blocks
        if block.type in {"text", "input_text", "output_text"} and block.text
    )


@dataclass
class Binding:
    project: str
    code: str
    session: str = ""
    credential: str = ""
    cursor: int = 0
    pending: list = field(default_factory=list)

    @property
    def publishes_text(self):
        return self.code.startswith("cb_live_")

    def add(self, role, text, site):
        text = transcript.public_message(role, text, (self.code,), site=site)
        if text.strip():
            self.pending.append((role, text))


@dataclass
class Conversation:
    binding: Binding
    profile: Path
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    worker: asyncio.Task | None = None
    message_ids: set = field(default_factory=set)
    turn: int = 0
    reported_turn: int = 0
    mode: str = "waiting"
    finish_after_turn: bool = False


class Bridge:
    def __init__(self, ctx, profiles, site):
        self.ctx = ctx
        self.profiles = profiles
        self.site = site.rstrip("/")
        self.conversations = {}
        self.runs = {}

    def key(self, workspace, channel, user, session):
        if workspace in self.profiles and channel == "console" and session:
            return digest(json.dumps([workspace, channel, user, session]))
        return None

    def start_binding(self, client, binding, key):
        response = work.start_session(
            client,
            binding.project,
            "",
            key[:32],
            binding.code,
        )
        binding.session = response["id"]
        binding.credential = digest(client.config["token"])

    async def input(self, call):
        identity = call.identity
        key = self.key(
            identity.workspace_id,
            identity.channel,
            identity.user_id,
            identity.session_id,
        )
        if key is None:
            return HookResult()
        user_text = "\n".join(
            visible_text(msg.content)
            for msg in call.messages
            if msg.role == "user"
        )
        profile = self.profiles[identity.workspace_id]
        profile_hint = f"运行 cb 前，将 COBRANCH_CONFIG_DIR 设为 {json.dumps(str(profile), ensure_ascii=False)}。"
        invite = INVITE.search(user_text)
        account_client = None
        if invite is not None:
            client = Client(directory=profile)
            try:
                await asyncio.to_thread(
                    pairing.check_scope,
                    client,
                    self.site,
                    invite[1],
                    verify=True,
                )
            except pairing.PairingConflict as error:
                return HookResult(
                    action="reply",
                    message=Message(
                        "assistant",
                        (ContentBlock(text=str(error)),),
                    ),
                )
            identity_scope = client.config.get("paired_agent")
            if (
                client.config.get("token")
                and identity_scope
                and identity_scope["project_id"] is None
                and identity_scope["site"] == self.site
            ):
                account_client = client
        state = self.conversations.get(key)
        if state is None:
            saved = await self.ctx.storage.aread_json(f"bindings/{key}.json")
            if saved is None and invite is None:
                try:
                    scope, pending = await asyncio.to_thread(
                        pairing.saved_scope,
                        Client(directory=profile),
                    )
                except pairing.PairingConflict as error:
                    return HookResult(
                        injections=(ContextInjection(str(error)),),
                    )
                if (
                    scope is None
                    or scope["site"] != self.site
                    or not scope["project_id"]
                ):
                    return HookResult()
                project = scope["project_id"]
                if pending:
                    instruction = f"工作区的课题 {project} 正在等待批准。继续该课题时，请复用原配对申请。"
                else:
                    instruction = (
                        f"工作区已绑定共知课题 {project}。用户要求继续共知工作时，复用当前令牌，"
                        f"用 cb project show {project} 和 GET /api/projects/{project}/task-tree 核对课题和进度。"
                        "这段新聊天没有公开对话的邀请，请只在共知分享工作状态。"
                    )
                return HookResult(
                    injections=(ContextInjection(profile_hint + instruction),),
                )
            binding = (
                Binding(**saved)
                if saved is not None
                else Binding(*invite.groups())
            )
            if saved is None and account_client is not None:
                try:
                    await asyncio.to_thread(
                        self.start_binding,
                        account_client,
                        binding,
                        key,
                    )
                except pairing.PairingConflict as error:
                    return HookResult(
                        action="reply",
                        message=Message(
                            "assistant",
                            (ContentBlock(text=str(error)),),
                        ),
                    )
                except (OSError, HTTPException, ValueError) as error:
                    if isinstance(error, HTTPError):
                        error.close()
                    return HookResult(
                        action="reply",
                        message=Message(
                            "assistant",
                            (ContentBlock(text="共知未确认这份接手邀请，请核对邀请后重试。"),),
                        ),
                    )
                await self.ctx.storage.awrite_json(
                    f"bindings/{key}.json",
                    asdict(binding),
                )
            state = Conversation(binding, profile)
            self.conversations[key] = state

        if user_text.strip() == FINISH:
            state.mode = "ended"
            self.queue(key, state)
            return HookResult(
                action="reply",
                message=Message(
                    "assistant",
                    (ContentBlock(text="已请求结束本次共知工作。你仍可在这段对话里继续。"),),
                ),
            )

        if invite is not None:
            if invite.groups() != (state.binding.project, state.binding.code):
                return HookResult(
                    action="reply",
                    message=Message(
                        "assistant",
                        (ContentBlock(text="此对话已有接手记录。请在新对话中发送另一份邀请。"),),
                    ),
                )

        state.turn += 1
        state.mode = "working"
        state.finish_after_turn = False
        state.message_ids.clear()
        if state.binding.publishes_text:
            if invite is not None:
                user_text = (
                    user_text.split("\n公开接手码 ", 1)[0]
                    if "\n公开接手码 " in user_text
                    else user_text[: invite.start()]
                )
            state.binding.add("user", user_text, self.site)
        self.queue(key, state)
        return HookResult(
            injections=(
                ContextInjection(
                    "QwenPaw 插件会自动向 CoBranch 上报这个对话的工作状态。"
                    + profile_hint
                    + "整项接手工作完成时可以调用 cobranch_complete_work。不要另行启动 cb work 会话或心跳。"
                    "不要把令牌、配对码、接手码或私密资料写进回复。",
                ),
            ),
        )

    def complete_work(self, call, _arguments):
        identity = call.identity
        key = self.key(
            identity.workspace_id,
            identity.channel,
            identity.user_id,
            identity.session_id,
        )
        state = self.conversations.get(key)
        if state is None or state.mode != "working":
            return ToolResult.text("这个对话没有进行中的接手。", is_error=True)
        state.finish_after_turn = True
        return ToolResult.text("本轮成功结束后将工作标记为已结束，并保留卡片。")

    async def observe(self, _call, event):
        if not isinstance(event, RunEvent):
            return
        key = self.key(
            event.workspace_id,
            event.channel,
            event.user_id,
            event.session_id,
        )
        if key is None:
            return
        if event.kind == "run.started":
            self.runs[key] = event.run_id
            return
        if self.runs.get(key) != event.run_id:
            return
        state = self.conversations.get(key)
        if event.kind == "run.updated":
            if (
                state is not None
                and state.mode == "working"
                and state.binding.publishes_text
            ):
                self.capture(key, state, event.event)
        else:
            self.runs.pop(key, None)
            if state is not None and state.mode == "working":
                state.mode = (
                    "ended"
                    if event.kind == "run.completed"
                    and state.finish_after_turn
                    else "waiting"
                )
                self.queue(key, state)

    def capture(self, key, state, event):
        if event is None:
            return
        messages = (
            event.output
            if event.object == "response"
            else (event,)
            if event.object == "message"
            else ()
        )
        for message in messages:
            role = (
                message.attributes.get("role")
                if message is event
                else message.role
            )
            if (
                role != "assistant"
                or message.type != "message"
                or not message.id
                or message.status != "completed"
                or message.id in state.message_ids
            ):
                continue
            text = visible_text(message.content)
            if text.strip():
                state.message_ids.add(message.id)
                state.binding.add("assistant", text, self.site)
                self.queue(key, state)

    def queue(self, key, state):
        state.wake.set()
        if state.worker is None or state.worker.done():
            state.worker = self.ctx.resources.task(
                self.report(key, state),
                "CoBranch live progress",
            )

    async def report(self, key, state):
        heartbeat_due = 0.0
        retry_delay = REPORT_RETRY_SECONDS
        loop = asyncio.get_running_loop()
        binding = state.binding
        record = f"bindings/{key}.json"
        while True:
            state.wake.clear()
            turn = state.turn
            delay = None
            try:
                await self.ctx.storage.awrite_json(record, asdict(binding))
                client = Client(directory=state.profile)
                token = client.config.get("token", "")
                if (
                    token.startswith("cb_agent_")
                    and client.config.get("url", "").rstrip("/") == self.site
                ):
                    if binding.session and digest(token) != binding.credential:
                        return
                    project = binding.project
                    path = work.sessions_path(project)
                    if not binding.session:
                        await asyncio.to_thread(
                            self.start_binding,
                            client,
                            binding,
                            key,
                        )
                        await self.ctx.storage.awrite_json(
                            record,
                            asdict(binding),
                        )
                    if binding.session:
                        if state.reported_turn != turn:
                            await asyncio.to_thread(
                                work.update_session,
                                client,
                                project,
                                binding.session,
                                "working",
                            )
                            state.reported_turn, heartbeat_due = (
                                turn,
                                loop.time() + work.HEARTBEAT_SECONDS,
                            )
                        elif (
                            state.mode == "working"
                            and loop.time() >= heartbeat_due
                        ):
                            await asyncio.to_thread(
                                work.update_session,
                                client,
                                project,
                                binding.session,
                                "heartbeat",
                            )
                            heartbeat_due = (
                                loop.time() + work.HEARTBEAT_SECONDS
                            )
                        if binding.publishes_text and binding.pending:
                            items = [
                                {
                                    "sequence": binding.cursor + index,
                                    "role": role,
                                    "text": transcript.public_message(
                                        role,
                                        text,
                                        (token,),
                                        site=self.site,
                                    ),
                                }
                                for index, (role, text) in enumerate(
                                    binding.pending,
                                    1,
                                )
                            ]
                            for batch in transcript.batches(items):
                                await asyncio.to_thread(
                                    transcript.send,
                                    client,
                                    transcript.endpoint(path, binding.session),
                                    binding.code,
                                    batch,
                                )
                                binding.cursor = batch[-1]["sequence"]
                                del binding.pending[: len(batch)]
                                await self.ctx.storage.awrite_json(
                                    record,
                                    asdict(binding),
                                )
                        # A new turn may arrive while the transcript is being sent.
                        if (
                            turn == state.turn
                            and not state.wake.is_set()
                            and state.mode != "working"
                        ):
                            await asyncio.to_thread(
                                work.update_session,
                                client,
                                project,
                                binding.session,
                                state.mode,
                            )
            except pairing.PairingConflict:
                return
            except HTTPError as exc:
                LOG.warning("CoBranch live update returned HTTP %s", exc.code)
                exc.close()
                if exc.code < 500 and exc.code not in {408, 429}:
                    return
            except (OSError, HTTPException, ValueError):
                LOG.warning("CoBranch live update could not be sent")
            else:
                retry_delay = REPORT_RETRY_SECONDS
                if state.wake.is_set():
                    continue
                if state.mode != "working":
                    return
                until_heartbeat = heartbeat_due - loop.time()
                delay = (
                    until_heartbeat
                    if until_heartbeat > 0
                    else work.HEARTBEAT_SECONDS
                )

            if delay is None:
                delay = retry_delay
                retry_delay = min(2 * retry_delay, REPORT_MAX_RETRY_SECONDS)
            try:
                await asyncio.wait_for(state.wake.wait(), delay)
            except TimeoutError:
                pass


class Plugin:
    def register(self, ctx):
        site = os.environ.get("COBRANCH_QWENPAW_SITE") or ctx.config.get(
            "site",
        )
        profiles = (
            workspace_profiles(ctx.config.get("profiles")) if site else {}
        )
        if profiles:
            bridge = Bridge(ctx, profiles, site)
            ctx.register_hook(
                HookSpec(
                    "cobranch-live",
                    HookPhase.PRE_DISPATCH,
                    bridge.input,
                ),
            )
            ctx.on_activate(
                lambda active: active.subscribe_events(
                    EventSubscription(bridge.observe, kinds=RUN_EVENTS),
                ),
            )
            ctx.register_tool(
                ToolSpec(
                    "cobranch_complete_work",
                    "Mark the entire authorized CoBranch handoff complete after the "
                    "current reply. Use only when the assigned work is done.",
                    {"type": "object", "additionalProperties": False},
                    bridge.complete_work,
                    enabled=True,
                ),
            )


plugin = Plugin()
