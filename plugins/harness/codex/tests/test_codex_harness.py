# -*- coding: utf-8 -*-
"""Core Codex protocol scenarios; only the CLI process is replaced."""

import asyncio
import json
import os
import sys
import zipfile
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from qwenpaw.app.chats.api import (
    ChatForkRequest,
    fork_chat_at_turn,
    get_fork_capability,
)
from qwenpaw.app.chats.harness_settings import check_harness_admission
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.plugins.harnesses import (
    HarnessAttachment,
    HarnessAttachmentKind,
    HarnessCallContext,
    HarnessCapabilities,
    HarnessContext,
    HarnessEventKind,
    HarnessMCPServerDefinition,
    HarnessRunRequest,
    HarnessRuntimeCapabilities,
    HarnessSkillDefinition,
    HarnessThreadBinding,
)
from qwenpaw.plugins.resources import ResourceOwner, ResourceScope
from qwenpaw.plugins.storage import PluginStorage
from qwenpaw.plugins.testing import PluginTestHost
from plugins.harness.codex import adapter, app_server
from plugins.harness.codex.adapter import CodexBackend
from plugins.harness.codex.app_server import (
    CodexAppServerClient,
    CodexAppServerError,
    CodexNotificationOverflowError,
)
from plugins.harness.codex.discovery import (
    resolve_codex_binary_info,
)


def command_event(item_id, method="item/completed", **item):
    item = {"id": item_id, "type": "commandExecution", **item}
    return CodexBackend._convert_notification(
        {"method": method, "params": {"item": item}},
    )


def test_declines_and_unknown_endings_keep_what_codex_reported():
    event = command_event("tool", status="declined")
    assert event.data["status"] == "declined"
    turn = {"id": "current", "status": "new-vendor-state"}
    event = CodexBackend._convert_notification(
        {"method": "turn/completed", "params": {"turn": turn}},
    )
    assert event.kind == HarnessEventKind.ERROR
    assert "unknown turn status" in event.text
    # Only a declined or unbilled request is named. The host keeps it out of
    # the history another Harness receives.
    for info, failure in (
        ("cyberPolicy", "provider_refusal"),
        ("usageLimitExceeded", "provider_quota"),
        ("serverOverloaded", None),
        ({"httpConnectionFailed": {"httpStatusCode": 502}}, None),
    ):
        error = {"message": "no", "codexErrorInfo": info}
        for method, params in (
            ("error", {"error": error}),
            (
                "turn/completed",
                {"turn": {"id": "t", "status": "failed", "error": error}},
            ),
        ):
            event = CodexBackend._convert_notification(
                {"method": method, "params": params},
            )
            assert event.kind == HarnessEventKind.ERROR
            assert event.data.get("failure") == failure
            # Only the end of the turn tells the host that it is over.
            over = "t" if method == "turn/completed" else None
            assert event.data.get("receipt") == over


def test_command_receipts_remain_distinct_through_public_history():
    from qwenpaw.app.chats.harness_history import _public_value
    from qwenpaw.runtime.backends.streaming import ToolStream
    from qwenpaw.schemas import AgentResponse

    tools = ToolStream(AgentResponse())
    for key in ("snapshot", "stream", "empty", "missing"):
        tools.start(command_event(key, "item/started"))
    for key, delta in (
        ("stream", "one"),
        ("snapshot", "two"),
        ("stream", "!"),
    ):
        progress = {
            "method": "item/commandExecution/outputDelta",
            "params": {"itemId": key, "delta": delta},
        }
        tools.progress(CodexBackend._convert_notification(progress))
    for key, snapshot, output, evidence in (
        ("empty", {"aggregatedOutput": ""}, "", "reported"),
        ("stream", {"aggregatedOutput": None}, "one!", "streamed"),
        ("snapshot", {"aggregatedOutput": "two!"}, "two!", "reported"),
        ("missing", {}, None, "unverified"),
    ):
        _, message = tools.complete(command_event(key, **snapshot))
        stored = message.content[0].model_dump_json()
        public = _public_value(stored, "tool")["tool"]
        assert public["call_id"] == key
        assert public["output"] == output
        assert public["output_evidence"] == evidence


def add_thread(threads, thread_id, *turns, cwd):
    thread = {"id": thread_id, "cwd": str(cwd), "turns": [*turns]}
    threads[thread_id] = thread
    return thread


class CodexProcess:
    """JSON lines at the process boundary, consumed by the real RPC client."""

    email, injection_error = "a@example.test", None
    reviewer_override, compact_starts = None, True
    unanswered = ()

    def __init__(self, args, environment, threads=None):
        self.threads = {} if threads is None else threads
        self.args, self.environment = args, environment
        self.requests, self.decisions = [], []
        self.lines, self.exited = asyncio.Queue(), asyncio.Event()
        self.returncode, self.stderr, self.counter = None, None, 0
        self.current = {}
        self.stdout = SimpleNamespace(readline=self.lines.get)
        self.stdin = SimpleNamespace(
            write=self.write,
            drain=AsyncMock(),
            close=self.terminate,
        )

    def emit(self, message):
        self.lines.put_nowait(json.dumps(message).encode() + b"\n")

    def notify(self, method, **params):
        self.emit({"method": method, "params": {**self.current, **params}})

    def complete(self, *, failed=False):
        thread = self.threads.get(self.current.get("threadId"))
        if thread and thread["turns"]:
            thread["turns"][-1]["status"] = "failed" if failed else "completed"
        self.notify(
            "turn/completed",
            turn={
                "id": self.current["turnId"],
                "status": "failed" if failed else "completed",
                "error": {"message": "Vendor turn failed"},
            },
        )

    def write(self, data):
        message = json.loads(data)
        if "method" not in message:
            self.decisions.append(message["result"])
            self.complete()
            return
        method, params = message["method"], message.get("params", {})
        self.requests.append((method, params))
        if "id" not in message or method in self.unanswered:
            return
        response = {}
        thread = self.threads.get(params.get("threadId"))
        if method == "thread/inject_items" and self.injection_error:
            self.emit({"id": message["id"], "error": self.injection_error})
            return
        elif thread and method in {"thread/read", "thread/resume"}:
            response = {"thread": thread}
        elif method == "account/read":
            response = {
                "account": {
                    "type": "chatgpt",
                    "email": self.email,
                    "accessToken": "private",
                },
            }
        elif method == "account/login/start":
            response = {"authUrl": "https://login.example.test"}
        elif method == "config/read":
            response = {"config": {"model_reasoning_effort": "high"}}
        elif method == "model/list":
            response = {
                "data": [
                    {
                        "model": name,
                        "defaultReasoningEffort": "medium",
                        "supportedReasoningEfforts": [
                            {"reasoningEffort": level} for level in levels
                        ],
                    }
                    for name, levels in (
                        ("gpt-test", ["medium", "high"]),
                        ("gpt-mini", ["low", "medium"]),
                    )
                ],
            }
        elif method == "skills/list":
            response = {
                "data": [{"skills": [{"name": "docs", "scope": "user"}]}],
            }
        elif method == "thread/start":
            model = params.get("model") or "gpt-resolved"
            thread = add_thread(
                self.threads,
                f"new-{len(self.threads) + 1}",
                cwd=params["cwd"],
            )
            response = {"model": model, "thread": thread}
        elif method == "thread/fork":
            turns = thread["turns"] if thread else []
            ids = [turn["id"] for turn in turns]
            tip = ids.index(params["lastTurnId"]) + 1 if turns else 0
            thread = add_thread(
                self.threads,
                "native-" + uuid.uuid4().hex,
                *turns[:tip],
                cwd=params["cwd"],
            )
            response = {"thread": thread}
        elif method == "thread/resume":
            response = {"thread": {"id": params["threadId"]}}
        elif method == "thread/read":
            user = {
                "id": "u",
                "type": "userMessage",
                "content": [{"type": "text", "text": "Old prompt"}],
            }
            answer = {"id": "a", "type": "agentMessage", "text": "Old answer"}
            response = {
                "thread": {
                    "turns": [
                        {
                            "id": "historical-turn",
                            "status": "completed",
                            "items": [user, answer],
                        },
                    ],
                },
            }
        elif method == "review/start":
            # The review runs on its own thread and reports before the reply.
            self.current = {"threadId": "review", "turnId": "review-turn"}
            self.notify("item/agentMessage/delta", itemId="r", delta="Early")
            response = {
                "reviewThreadId": "review",
                "turn": {"id": "review-turn"},
            }
        elif method == "turn/start":
            self.previous_turn = self.current.get("turnId", "old-turn")
            self.current = {
                "threadId": params["threadId"],
                "turnId": f"turn-{len(self.requests)}",
            }
            if thread:
                turn = {"id": self.current["turnId"], "status": "inProgress"}
                thread["turns"].append(turn)
            response = {"turn": {"id": self.current["turnId"]}}
        if method in {"thread/start", "thread/resume"}:
            response[
                "approvalsReviewer"
            ] = self.reviewer_override or params.get(
                "approvalsReviewer",
            )
        self.emit({"id": message["id"], "result": response})
        if method == "thread/compact/start":
            self.current = {**params, "turnId": "compact"}
            if self.compact_starts:
                self.notify("turn/started", turn={"id": "compact"})
            self.complete()
        if method == "review/start":
            self.review_replied()
        if method == "turn/start":
            self.start_turn(params["input"][0]["text"])

    def review_replied(self):
        self.complete()

    def start_turn(self, prompt):
        if prompt == "approve":
            self.emit(
                {
                    "id": 900,
                    "method": "item/commandExecution/requestApproval",
                    "params": {
                        **self.current,
                        "itemId": "tool",
                        "command": "pytest",
                    },
                },
            )
        elif prompt == "wait":
            self.notify(
                "item/agentMessage/delta",
                itemId="answer",
                delta="Working",
            )
        else:
            # A result from a cancelled native turn must not enter this turn.
            self.notify(
                "item/agentMessage/delta",
                turnId=self.previous_turn,
                delta="STALE",
            )
            self.notify(
                "item/agentMessage/delta",
                itemId="answer",
                delta="Done",
            )
            tool = {
                "id": "tool",
                "type": "commandExecution",
                "command": "pytest",
            }
            self.notify("item/started", item=tool)
            self.notify(
                "item/completed",
                item={**tool, "aggregatedOutput": "1 passed", "exitCode": 0},
            )
            self.complete(failed=prompt == "fail")

    def terminate(self):
        self.returncode = 0
        self.exited.set()

    async def wait(self):
        await self.exited.wait()
        return self.returncode


@pytest.fixture(name="runtime")
async def make_runtime(tmp_path, monkeypatch):
    binary = tmp_path / "codex"
    binary.touch()
    binary.chmod(0o755)
    monkeypatch.setenv("CODEX_BINARY", str(binary))
    state = tmp_path / "workspace" / "plugin-data" / "qwenpaw-harness-codex"
    state.mkdir(parents=True)
    owner = ResourceOwner("qwenpaw-harness-codex", 1, "workspace")
    context = HarnessContext(
        owner.plugin_id,
        1,
        "workspace",
        state.parents[1],
        state,
        PluginStorage(state, lambda: None),
        ResourceScope(owner, lambda: None),
        SimpleNamespace(),
    )
    processes, backends, threads = [], [], {}

    async def spawn(*args, **kwargs):
        if args[1:3] == ("mcp", "list"):
            records = [
                {
                    "name": "docs",
                    "enabled": True,
                    "transport": {"type": "streamable_http"},
                },
            ]
            process = CodexProcess(args, {})
            process.terminate()
            process.communicate = AsyncMock(
                return_value=(json.dumps(records).encode(), b""),
            )
            return process
        process = CodexProcess(args, kwargs["env"], threads)
        processes.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    def backend():
        value = CodexBackend(
            context,
            client=CodexAppServerClient(binary=str(binary)),
        )
        backends.append(value)
        return value

    def call(user="alice", session="chat", **kwargs):
        return HarnessCallContext(
            f"{user}-{session}",
            session,
            user,
            "console",
            context.workspace_dir,
            {},
            None,
            context.resources.child(instance_id="call"),
            **kwargs,
        )

    yield SimpleNamespace(
        context=context,
        call=call,
        backend=backend,
        processes=processes,
        add_thread=partial(add_thread, threads, cwd=context.workspace_dir),
        binary=binary,
    )
    for value in backends:
        await value.close()


async def collect(backend, call, prompt="Continue", attachments=(), **turn):
    request = HarnessRunRequest(prompt, attachments, **turn)
    async with asyncio.timeout(3):
        return [event async for event in backend.run_turn(call, request)]


async def until_working(stream):
    """Return what a turn reported before its first text."""
    kinds = []
    async for event in stream:
        if event.text == "Working":
            return kinds
        kinds.append(event.kind)


def methods(process):
    return [method for method, _ in process.requests]


def test_codex_auto_discovery_uses_local_cli_before_the_sdk(
    tmp_path,
    monkeypatch,
):
    from plugins.harness.codex import discovery

    name = "codex.exe" if discovery.sys.platform == "win32" else "codex"
    local, standalone, sdk = (
        tmp_path / root / name for root in ("bin", "standalone", "sdk")
    )
    for binary in (local, standalone, sdk):
        binary.parent.mkdir()
        binary.touch(mode=0o755)
    lookup = Mock(return_value=sdk)
    monkeypatch.setattr(discovery, "bundled_cli_candidate", lookup)
    env = {"PATH": str(local.parent)}

    def resolve(configured=None):
        return resolve_codex_binary_info(
            configured,
            environ=env,
            install_candidates=[(standalone, "standalone")],
        )

    assert resolve().path == local
    assert resolve(str(tmp_path / "bad")) is None
    env["CODEX_BINARY"] = str(standalone)
    assert resolve().source == "environment"
    assert resolve(str(local)).path == local
    env["CODEX_BINARY"] = str(tmp_path / "bad")
    assert resolve() is None
    del env["CODEX_BINARY"]
    local.unlink()
    assert resolve().source == "standalone"
    lookup.assert_not_called()
    standalone.unlink()
    assert resolve().source == "python-sdk"
    lookup.assert_called_once_with()
    sdk.unlink()
    assert resolve() is None


async def test_discovery_accounts_and_models(runtime):
    assert (
        resolve_codex_binary_info(str(runtime.binary)).source == "configured"
    )
    backend, call = runtime.backend(), runtime.call()
    status = await backend.status(call)
    assert status.installed and status.authenticated
    assert status.runtime_source == "configured"
    assert status.account == {"type": "chatgpt", "email": "a@example.test"}
    assert (await backend.start_login(call)).data[
        "authUrl"
    ] == "https://login.example.test"
    models = await backend.models(call)
    assert [(m.id, m.default_reasoning_effort) for m in models] == [
        ("gpt-test", "high"),
        ("gpt-mini", "medium"),
    ]
    missing = CodexBackend(
        runtime.context,
        binary=str(runtime.binary.parent / "missing"),
    )
    try:
        unavailable = await missing.status(call)
        assert unavailable.installed is False and "Repair" in unavailable.error
    finally:
        await missing.close()


@pytest.mark.parametrize("failed", [False, True])
async def test_turn_settings_attachments_and_protocol_events(runtime, failed):
    backend = runtime.backend()
    call = replace(
        runtime.call(),
        settings={
            "model": "gpt-test",
            "reasoning_effort": "high",
            "sandbox": "read-only",
            "approval_policy": "on-request",
        },
    )
    image, document = call.cwd / "screen.png", call.cwd / "notes.txt"
    events = await collect(
        backend,
        call,
        "fail" if failed else "Review",
        (
            HarnessAttachment(HarnessAttachmentKind.IMAGE, image),
            HarnessAttachment(HarnessAttachmentKind.FILE, document),
        ),
    )
    assert [e.kind for e in events] == [
        HarnessEventKind.SESSION_BOUND,
        HarnessEventKind.TURN_BOUNDARY,
        HarnessEventKind.TEXT_DELTA,
        HarnessEventKind.TOOL_STARTED,
        HarnessEventKind.TOOL_COMPLETED,
        HarnessEventKind.ERROR if failed else HarnessEventKind.COMPLETED,
    ]
    assert events[1].data["boundary_id"].startswith("turn-")
    assert events[2].text == "Done"
    assert events[2].data["model"] == "gpt-test"
    assert (events[3].tool_name, events[3].data["arguments"]["command"]) == (
        "shell",
        "pytest",
    )
    assert events[4].text == "1 passed" and events[4].data["exit_code"] == 0
    if failed:
        assert events[-1].text == "Vendor turn failed"
    requests = dict(runtime.processes[-1].requests)
    thread, turn = requests["thread/start"], requests["turn/start"]
    assert thread["model"] == turn["model"] == "gpt-test"
    assert thread["sandbox"] == "read-only" and turn["sandboxPolicy"] == {
        "type": "readOnly",
    }
    assert thread["approvalPolicy"] == turn["approvalPolicy"] == "on-request"
    assert turn["effort"] == "high"
    assert turn["input"][1:] == [
        {"type": "localImage", "path": str(image)},
        {"type": "text", "text": f"Attached file notes.txt: {document}"},
    ]


@pytest.mark.parametrize(
    "model, effort, sent",
    [
        ("gpt-mini", "low", "low"),
        ("gpt-mini", "high", "medium"),  # unsupported by this model
        ("gpt-mini", None, "medium"),  # so is the CLI setting
        ("gpt-test", None, "high"),
        ("gpt-hidden", "high", "high"),  # not in the picker catalog
        (None, "high", "high"),
    ],
)
async def test_turn_sends_the_effort_shown_for_its_model(
    runtime,
    model,
    effort,
    sent,
):
    settings = {"model": model, "reasoning_effort": effort}
    backend, call = runtime.backend(), runtime.call()
    call = replace(call, settings=settings)
    # A run that the host did not prepare sends the level it was given.
    await collect(backend, call, "Review")
    async with backend.prepare_turn(call, None) as prepared:
        await collect(backend, call, "Review", prepared=prepared)
    given, shown = (
        dict(process.requests)["turn/start"].get("effort")
        for process in runtime.processes
    )
    assert (given, shown) == (effort, sent)


async def test_scoped_skills_and_mcp_projection(runtime):
    backend, call = runtime.backend(), runtime.call()
    skill = call.cwd / "skills" / "review"
    capabilities = HarnessRuntimeCapabilities(
        skills=(HarnessSkillDefinition("review", skill),),
        mcp_servers=(
            HarnessMCPServerDefinition(
                "docs",
                "Docs",
                "streamable_http",
                url="https://mcp.example.test",
                headers={"Authorization": "Bearer secret"},
                tools=("read", "write"),
                tool_policies={"read": "allow", "write": "deny"},
            ),
        ),
    )
    await collect(backend, replace(call, runtime_capabilities=capabilities))
    process = runtime.processes[-1]
    assert (
        "skills/extraRoots/set",
        {"extraRoots": [str(skill)]},
    ) in process.requests
    assert "secret" not in "\n".join(process.args)
    assert "Bearer secret" in process.environment.values()
    assert any('enabled_tools=["read"]' in arg for arg in process.args)
    skills, servers = await backend.discover_skills(
        call,
    ), await backend.discover_mcp(
        call,
    )
    assert [(s.name, s.scope, s.read_only) for s in skills] == [
        ("docs", "provider", True),
    ]
    assert [(s.name, s.scope, s.read_only) for s in servers] == [
        ("docs", "provider", True),
    ]
    assert all(
        str(call.cwd) == p["cwds"][0]
        for m, p in process.requests
        if m == "skills/list"
    )


async def test_listing_skills_opens_no_thread_and_keeps_an_existing_one(
    runtime,
):
    skill = runtime.context.workspace_dir / "skills" / "review"
    call = replace(
        runtime.call(managed_session=True),
        runtime_capabilities=HarnessRuntimeCapabilities(
            skills=(HarnessSkillDefinition("review", skill),),
        ),
    )
    backend = runtime.backend()
    text, done = await backend.run_command(call, "skills", "")
    assert text.text == "Codex skills:\n- docs"
    assert done.kind == HarnessEventKind.COMPLETED
    process = runtime.processes[-1]
    assert dict(process.requests)["skills/extraRoots/set"] == {
        "extraRoots": [str(skill)],
    }
    assert dict(process.requests)["skills/list"]["cwds"] == [str(call.cwd)]
    assert not any(name.startswith("thread/") for name in methods(process))
    assert process.exited.is_set()

    runtime.add_thread("used", {"id": "last", "status": "completed"})
    async with backend.prepare_turn(call, None) as prepared:
        namespace = prepared.namespace
    binding = HarnessThreadBinding(namespace, "used", "last")
    bound, *_ = await backend.run_command(
        replace(call, thread_binding=binding),
        "skills",
        "",
    )
    assert bound.data == {
        "external_session_id": "used",
        "namespace": namespace,
    }
    assert "thread/start" not in methods(runtime.processes[-1])


def test_an_account_without_an_identifier_keeps_one_namespace():
    """An API key reports only its type, and a custom provider no account.
    Their chats continue their threads unless the profile changes."""
    name = CodexBackend._account_namespace
    key, signed_in = {"type": "apiKey"}, {"type": "chatgpt", "email": "a@b.c"}
    assert name(key, {}) == name(key, {}) != name(signed_in, {})
    assert name({}, {}) == name({}, {}) != name(key, {})
    assert name(key, {}) != name(key, {"model_provider": "other"})


async def test_old_chat_requires_matching_mapping_workspace_and_native_tip(
    runtime,
    monkeypatch,
):
    backend, call = runtime.backend(), runtime.call()
    old = runtime.context.workspace_dir / "harnesses" / "codex_sessions.json"
    old.parent.mkdir()
    chat = json.dumps(["alice", "console", "chat"])
    old.write_text(json.dumps({chat: "old"}))
    runtime.add_thread("old", {"id": "last", "status": "completed"})
    binding = HarnessThreadBinding(None, "old", "last", legacy=True)
    await backend.verify_thread(call, binding=binding)
    async with backend.prepare_turn(call, binding) as prepared:
        assert prepared.thread_id == "old" and prepared.namespace is None
        # The turn that runs now still names the account that runs it.
        assert prepared.account
        assert methods(runtime.processes[-1]).count("thread/resume") == 1
    # A command adds a turn that names the account too. The thread itself
    # stays without an attested account.
    managed = replace(call, managed_session=True, thread_binding=binding)
    bound, boundary, *_ = await backend.run_command(managed, "compact", "")
    assert bound.data["namespace"] is None
    assert boundary.data["namespace"] == prepared.account
    # A completion ends the command also where no start was seen.
    monkeypatch.setattr(CodexProcess, "compact_starts", False)
    ended = await backend.run_command(managed, "compact", "")
    assert ended[1].data == boundary.data
    for wrong_call, wrong_binding, reason in (
        (runtime.call("bob"), binding, "mapping"),
        (replace(call, cwd=call.cwd / "different"), binding, "project"),
        (call, replace(binding, receipt="stale"), "history"),
        # A later turn may have named the account of the thread.
        (call, replace(binding, account="other"), "another account"),
    ):
        with pytest.raises(CodexAppServerError, match=reason):
            await backend.verify_thread(wrong_call, binding=wrong_binding)
        with pytest.raises(CodexAppServerError, match=reason):
            async with backend.prepare_turn(wrong_call, wrong_binding):
                pytest.fail("The thread was opened")
        assert "thread/resume" not in methods(runtime.processes[-1])
    known = replace(binding, account=prepared.account)
    await backend.verify_thread(call, binding=known)
    # The same directory under another path, such as one through a link, is
    # the same project.
    link = call.cwd.with_name(call.cwd.name + "-link")
    link.symlink_to(call.cwd, target_is_directory=True)
    linked = replace(call, cwd=link)
    await backend.verify_thread(linked, binding=binding)
    for process in runtime.processes:
        assert not {"thread/start", "turn/start"} & set(methods(process))
    # Some mounts number nothing. Every path on them would be the same.
    numbered = os.stat

    def unnumbered(path, **how):
        mode, _, *rest = numbered(path, **how)
        return os.stat_result((mode, 0, *rest))

    monkeypatch.setattr(os, "stat", unnumbered)
    changed_case = call.cwd.with_name(call.cwd.name.swapcase())
    for other in (linked, replace(call, cwd=changed_case)):
        with pytest.raises(CodexAppServerError, match="project"):
            await backend.verify_thread(other, binding=binding)


async def test_account_change_blocks_chat_admission_before_dispatch(
    runtime,
    monkeypatch,
):
    from qwenpaw.app.chats.harness_session import HarnessResumeState
    from qwenpaw.runtime.backends.execution import BackendExecution

    backend, call = runtime.backend(), runtime.call()
    account = {"type": "chatgpt", "email": CodexProcess.email}
    binding = {
        "external_session_id": "bound",
        "namespace": backend._account_namespace(account, {}),
        "cwd": str(call.cwd),
    }
    runtime.add_thread("bound", {"id": "last", "status": "completed"})
    state = HarnessResumeState(
        binding=binding,
        receipt="last",
        revision="test-revision",
    )
    capabilities = HarnessCapabilities(
        session_handoff=True,
        verified_resume=True,
    )
    descriptor = SimpleNamespace(status="available", capabilities=capabilities)
    store = SimpleNamespace(harness_resume_state=lambda **_: state)
    # The call context carries the identity a saved chat has.
    chat = ChatSpec(
        session_id=call.session_id,
        user_id=call.user_id,
        channel=call.channel,
    )
    workspace = SimpleNamespace(
        config=object(),
        chat_manager=SimpleNamespace(
            get_chat_id_by_session=AsyncMock(return_value=chat.id),
            get_chat=AsyncMock(return_value=chat),
        ),
        chat_harness=AsyncMock(return_value="codex"),
        harness_project=AsyncMock(return_value=call.cwd),
        transcript_store=store,
        sessions=SimpleNamespace(is_replying=lambda _: False),
    )
    workspace.backend_runtime = BackendExecution(
        call.cwd,
        workspace=workspace,
        registry=SimpleNamespace(describe=lambda _: descriptor),
    )

    async def verify(harness, operation, *, cwd, binding, **identity):
        assert (harness, operation) == ("codex", "verify_thread")
        assert cwd == call.cwd and identity["session_id"] == call.session_id
        await backend.verify_thread(call, binding=binding)

    monkeypatch.setattr(workspace.backend_runtime, "call", verify)
    assert (await check_harness_admission(workspace, chat))["issue"] is None
    assert "thread/read" in methods(runtime.processes[-1])

    monkeypatch.setattr(CodexProcess, "email", "b@example.test")
    issue = (await check_harness_admission(workspace, chat))["issue"]
    assert issue["code"] == "harness_resume_unverified"
    consent = {"revision": "test-revision", "project": str(call.cwd)}
    assert issue["replacement"] == consent
    assert methods(runtime.processes[-1]) == [
        "initialize",
        "initialized",
        "account/read",
        "config/read",
    ]


async def test_unsent_upstream_fork_verifies_parent_before_saving_child(
    runtime,
):
    backend, call = runtime.backend(), runtime.call()
    child = runtime.add_thread(
        "child",
        {"id": "inherited", "status": "completed"},
    )
    child["forkedFromId"] = "parent"
    binding = HarnessThreadBinding(
        None,
        "child",
        "inherited",
        legacy=True,
        legacy_fork_parent="parent",
    )
    saved = runtime.context.state_dir / "codex_sessions.json"
    wrong = replace(binding, legacy_fork_parent="other")
    with pytest.raises(CodexAppServerError, match="fork parent"):
        await backend.verify_thread(call, binding=wrong)
    await backend.verify_thread(call, binding=binding)
    assert not saved.exists()
    async with backend.prepare_turn(call, binding) as prepared:
        assert prepared.thread_id == "child"
    assert json.loads(saved.read_text()) == {
        json.dumps(["alice", "console", "chat"]): "child",
    }
    for process in runtime.processes:
        assert not {"thread/start", "turn/start"} & set(methods(process))


async def test_a_fork_is_forked_again_at_a_turn_it_inherited(runtime):
    """The receipt of that turn names the thread it was recorded for, here
    the parent's. That thread is forked, and only the copy is read back."""
    backend, call = runtime.backend(), runtime.call(managed_session=True)
    runtime.add_thread("parent", {"id": "inherited", "status": "completed"})
    receipt = {
        "boundary_kind": "turn",
        "boundary_id": "inherited",
        "external_session_id": "parent",
    }
    again = await backend.fork_session(call, boundary=receipt)
    assert again.receipt == "inherited" and again.thread_id != "parent"
    requests = runtime.processes[-1].requests
    assert dict(requests)["thread/fork"]["threadId"] == "parent"
    read = [asked for method, asked in requests if method == "thread/read"]
    assert [asked["threadId"] for asked in read] == [again.thread_id]


async def test_only_the_account_that_made_a_turn_forks_it(
    runtime,
    monkeypatch,
):
    backend, call = runtime.backend(), runtime.call(managed_session=True)
    runtime.add_thread("parent", {"id": "last", "status": "completed"})
    receipt = {
        "boundary_kind": "turn",
        "boundary_id": "last",
        "external_session_id": "parent",
    }
    # A turn from before accounts were recorded names none. The account
    # that forks it is the one the copy is known by.
    first = await backend.fork_session(call, boundary=receipt)
    made = {**receipt, "namespace": first.namespace}
    again = await backend.fork_session(call, boundary=made)
    assert again.namespace == first.namespace
    monkeypatch.setattr(CodexProcess, "email", "b@example.test")
    with pytest.raises(CodexAppServerError, match="another account"):
        await backend.fork_session(call, boundary=made)
    assert "thread/fork" not in methods(runtime.processes[-1])
    other = await backend.fork_session(call, boundary=receipt)
    assert other.namespace not in (None, first.namespace)


async def test_a_copy_of_a_copy_forks_an_old_turn_only_by_its_known_account(
    runtime,
    monkeypatch,
):
    """Only a later turn of the first chat names the account of the thread.
    No copy takes that turn over, and each copy goes on in its own thread."""
    from qwenpaw.runtime.backends.execution import BackendExecution
    from tests.unit.app.harness_chat import CHAT, Chats, HarnessChat, fork

    backend, call = runtime.backend(), runtime.call()
    chat = HarnessChat(runtime.context.state_dir / "chats")
    capabilities = HarnessCapabilities(
        session_handoff=True,
        verified_resume=True,
        fork_mode="turn",
    )
    descriptor = SimpleNamespace(
        id="codex",
        status="available",
        capabilities=capabilities,
    )
    host = BackendExecution(
        call.cwd,
        workspace=SimpleNamespace(
            config=None,
            transcript_store=chat.catalog,
            chat_manager=Chats(),
            harness_project=AsyncMock(return_value=call.cwd),
        ),
        registry=SimpleNamespace(describe=lambda _: descriptor),
    )
    entry = SimpleNamespace(spec=descriptor)
    monkeypatch.setattr(host, "_entry", lambda _: entry)

    @asynccontextmanager
    async def invocation(*_, **__):
        yield backend, call

    monkeypatch.setattr(host, "_invocation", invocation)

    def answered(who, turn, thread, **known):
        ran = dict(who, turn_id=turn)
        receipt = {"provider": "codex", "external_session_id": thread}
        receipt |= {"boundary_kind": "turn", "boundary_id": turn, **known}
        chat.catalog.start_turn(**ran, harness="codex")
        chat.catalog.record_provider_fact(
            **ran,
            kind="turn_boundary",
            data=receipt,
        )
        chat.catalog.finish_turn(**ran, status="completed")

    async def forked(source, turn, name):
        """Fork the thread and the chat, and bind one to the other."""
        made = chat.catalog.read_provider_state(**source)["boundaries"]
        bound = await host.call(
            "codex",
            "fork_session",
            {},
            **source,
            boundary=made[turn],
        )
        copy = fork(chat, turn, source, name)
        chat.catalog.record_provider_fact(
            **copy,
            kind="session_bound",
            data={"provider": "codex", **bound.data},
        )
        return copy, bound.data["external_session_id"]

    old, later, own = (
        {"id": turn, "status": "completed"}
        for turn in ("old", "later", "child-own")
    )
    login = {"type": "chatgpt", "email": CodexProcess.email}
    account = {"namespace": backend._account_namespace(login, {})}
    runtime.add_thread("codex-1", old, later)
    answered(CHAT, "old", "codex-1")
    answered(CHAT, "later", "codex-1", **account)
    child, thread = await forked(CHAT, "old", "child")
    runtime.add_thread(thread, old, own)
    answered(child, "child-own", thread, **account)
    grandchild, _ = await forked(child, "child-own", "grandchild")
    last, _ = await forked(grandchild, "old", "last")

    monkeypatch.setattr(CodexProcess, "email", "b@example.test")
    for source in (CHAT, child, grandchild, last):
        with pytest.raises(CodexAppServerError, match="another account"):
            await forked(source, "old", "refused")
        asked = methods(runtime.processes[-1])
        assert not {"thread/fork", "thread/read"} & set(asked)
        # Who made the turn is still not known.
        made = chat.catalog.read_provider_state(**source)["boundaries"]
        assert "namespace" not in made["old"]
    chat.catalog.close()


async def test_legacy_session_reopens_with_same_identity_and_clears(runtime):
    old = runtime.context.workspace_dir / "harnesses" / "codex_sessions.json"
    old.parent.mkdir()
    old.write_text('{"chat":"native-old"}')
    first, call = runtime.backend(), runtime.call()
    await collect(first, call)
    assert ("thread/resume", {"threadId": "native-old"}) in runtime.processes[
        -1
    ].requests
    await first.close()
    second = runtime.backend()
    await collect(second, call)
    process = runtime.processes[-1]
    assert ("thread/resume", {"threadId": "native-old"}) in process.requests
    await collect(second, runtime.call("bob"))
    saved = json.loads(
        (runtime.context.state_dir / "codex_sessions.json").read_text(),
    )
    assert saved[json.dumps(["alice", "console", "chat"])] == "native-old"
    assert saved[json.dumps(["bob", "console", "chat"])] != "native-old"
    assert [item.text for item in await second.history(call)] == [
        "Old prompt",
        "Old answer",
    ]
    native_turns = await second.turn_history(
        call,
        external_session_id="native-old",
    )
    assert native_turns[0][0] == "historical-turn"
    assert [item.text for item in native_turns[0][1]] == [
        "Old prompt",
        "Old answer",
    ]
    assert not any(
        method in {"thread/start", "thread/resume", "turn/start"}
        for method, _ in runtime.processes[-1].requests
    )
    child = await second.fork_session(
        call,
        boundary={
            "boundary_kind": "turn",
            "boundary_id": "historical-turn",
            "external_session_id": "native-old",
        },
    )
    assert (
        "thread/fork",
        {
            "threadId": "native-old",
            "lastTurnId": "historical-turn",
            "cwd": str(call.cwd),
        },
    ) in runtime.processes[-1].requests
    await second.bind_session(call, child)
    await collect(second, call)
    assert ("thread/resume", {"threadId": child}) in process.requests
    # The old map records no account or worktree. A managed takeover must
    # rebuild from public history until the host has a verified binding.
    async with second.prepare_turn(call, None) as managed:
        assert managed.thread_id != "native-old"
        assert "thread/resume" not in dict(runtime.processes[-1].requests)
    binding = HarnessThreadBinding(managed.namespace, managed.thread_id)
    await second.verify_thread(call, binding=binding)
    checked = set(methods(runtime.processes[-1]))
    assert "thread/read" in checked
    assert not {"turn/start", "thread/resume", "thread/start"} & checked
    stale = replace(binding, receipt="stale")
    with pytest.raises(CodexAppServerError, match="history no longer matches"):
        await second.verify_thread(call, binding=stale)
    await second.reset_session(call)
    assert await second.history(call) == ()
    await collect(second, call)
    assert dict(process.requests)["turn/start"]["threadId"] != "native-old"
    assert old.read_text() == '{"chat":"native-old"}'


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [("approved", "accept"), ("rejected", "decline")],
)
async def test_approval_and_other_rpc_can_progress(runtime, outcome, expected):
    entered, release = asyncio.Event(), asyncio.Event()
    seen = []

    async def decide(summary, *, timeout):
        seen.append(
            (summary.tool_name, summary.parameters["command"], timeout),
        )
        entered.set()
        await release.wait()
        return outcome

    backend = runtime.backend()
    call = runtime.call(_request_approval=decide)
    task = asyncio.create_task(collect(backend, call, "approve"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await asyncio.wait_for(backend.models(call), 2))[
            0
        ].id == "gpt-test"
        assert not task.done()
        release.set()
        assert (await task)[-1].kind == HarnessEventKind.COMPLETED
        assert runtime.processes[-1].decisions == [{"decision": expected}]
        assert seen == [("Codex command", "pytest", 300)]
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_refusal_answers_each_kind_of_approval_request(runtime):
    backend = runtime.backend()
    asked = AsyncMock(return_value="rejected")
    backend._thread_contexts["thread"] = runtime.call(_request_approval=asked)
    for kind, severity, refused in (
        ("commandExecution", "high", {"decision": "decline"}),
        ("fileChange", "medium", {"decision": "decline"}),
        ("permissions", "high", {"permissions": {}, "scope": "turn"}),
    ):
        answer = await backend._handle_server_request(
            {
                "method": f"item/{kind}/requestApproval",
                "params": {"threadId": "thread", "itemId": "item"},
            },
        )
        assert answer == refused
        assert asked.await_args.args[0].severity == severity
    assert asked.await_count == 3


async def test_chat_review_modes_apply_to_each_turn(runtime, monkeypatch):
    from plugins.harness.codex.main import plugin

    register = Mock()
    plugin.register(SimpleNamespace(register_harness=register))
    capabilities = register.call_args.args[0].capabilities
    presets = {preset.id: preset for preset in capabilities.approval_presets}
    backend = runtime.backend()
    approve = AsyncMock(return_value="approved")
    call = runtime.call(_request_approval=approve)
    expected = {
        "ask": ("workspaceWrite", "on-request"),
        "read-only": ("readOnly", "on-request"),
        "workspace": ("workspaceWrite", "never"),
        "full-access": ("dangerFullAccess", "never"),
    }
    assert list(presets) == list(expected)
    binding = None
    for preset, (sandbox, policy) in expected.items():
        # A reviewer left in Agent settings does not replace the person.
        settings = {**presets[preset].settings, "approvals_reviewer": "auto"}
        call = replace(call, settings=settings, managed_session=True)
        async with backend.prepare_turn(call, binding) as prepared:
            asks = preset in ("ask", "read-only")
            request = HarnessRunRequest(
                "approve" if asks else "ok",
                prepared=prepared,
            )
            events = [e async for e in backend.run_turn(call, request)]
            assert events[-1].kind == HarnessEventKind.COMPLETED
            requests = dict(runtime.processes[-1].requests)
            thread = requests["thread/resume" if binding else "thread/start"]
            turn = requests["turn/start"]
            assert turn["sandboxPolicy"]["type"] == sandbox
            for params in (thread, turn):
                assert params["approvalPolicy"] == policy
                assert params["approvalsReviewer"] == "user"
            binding = HarnessThreadBinding(
                prepared.namespace,
                prepared.thread_id,
                runtime.processes[-1].current["turnId"],
            )
    # A person decides for "ask". A read-only turn is refused without asking.
    assert approve.await_count == 1
    decisions = [d["decision"] for p in runtime.processes for d in p.decisions]
    assert decisions == ["accept", "decline"]

    # A session the host does not manage runs as it always did. It starts
    # with the policy its settings name, its turn names none of its own,
    # and a person decides also in a read-only turn.
    other = replace(
        runtime.call("bob", _request_approval=approve),
        settings={"sandbox": "read-only"},
    )
    await collect(backend, other, "approve")
    requests = dict(runtime.processes[-1].requests)
    thread, turn = requests["thread/start"], requests["turn/start"]
    assert thread["sandbox"] == "read-only"
    assert thread["approvalPolicy"] == "on-request"
    assert turn["sandboxPolicy"] == {"type": "readOnly"}
    for params in (thread, turn):
        assert "approvalsReviewer" not in params
    assert "approvalPolicy" not in turn
    assert "features.goals=false" not in runtime.processes[-1].args
    assert approve.await_count == 2
    assert runtime.processes[-1].decisions[-1] == {"decision": "accept"}

    # A CLI that ignored a request for human review must not receive input.
    monkeypatch.setattr(CodexProcess, "reviewer_override", "auto_review")
    call = replace(call, settings=presets["ask"].settings)
    with pytest.raises(CodexAppServerError, match="selected permissions"):
        async with backend.prepare_turn(call, binding):
            pytest.fail("Unexpected reviewer accepted")
    assert "turn/start" not in methods(runtime.processes[-1])


def test_interrupted_codex_tip_must_match_id_and_status(tmp_path):
    binding = HarnessThreadBinding("account", "t", "last", interrupted=True)
    tip = {"id": "last", "status": "interrupted"}
    thread = {"id": "t", "cwd": str(tmp_path), "turns": [tip]}
    check = CodexBackend._check_bound_thread
    assert check({"thread": thread}, binding, tmp_path) is thread
    for changed, status in (
        ({"interrupted": False}, "interrupted"),
        ({"receipt": "old"}, "interrupted"),
        ({}, "completed"),
        ({}, "inProgress"),
        ({}, "failed"),
    ):
        tip["status"] = status
        with pytest.raises(CodexAppServerError):
            check({"thread": thread}, replace(binding, **changed), tmp_path)


@pytest.mark.parametrize(
    "status, continues",
    [("failed", True), ("completed", True), ("interrupted", False)],
)
def test_a_failed_codex_tip_is_known_by_its_id(tmp_path, status, continues):
    """Some versions of the CLI read such a turn back as completed."""
    binding = HarnessThreadBinding("account", "t", "last", failed=True)
    tip = {"id": "last", "status": status}
    thread = {"id": "t", "cwd": str(tmp_path), "turns": [tip]}
    check = partial(CodexBackend._check_bound_thread, {"thread": thread})
    if continues:
        assert check(binding, tmp_path) is thread
    with pytest.raises(CodexAppServerError):
        check(
            replace(binding, receipt="old") if continues else binding,
            tmp_path,
        )


async def test_cancel_then_continue_and_close_reaps_client(runtime):
    backend, call = runtime.backend(), runtime.call()
    ready = asyncio.Event()
    receipts = []

    async def consume():
        request = HarnessRunRequest("wait", on_interrupt=receipts.append)
        async for event in backend.run_turn(call, request):
            if event.kind == HarnessEventKind.TEXT_DELTA:
                ready.set()

    task = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(ready.wait(), 2)
        process = runtime.processes[-1]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        interrupted = dict(process.requests)["turn/interrupt"]
        assert interrupted == process.current
        assert receipts == [interrupted["turnId"]]
        events = await collect(backend, call)
        assert [
            e.text for e in events if e.kind == HarnessEventKind.TEXT_DELTA
        ] == [
            "Done",
        ]
        assert events[-1].kind == HarnessEventKind.COMPLETED
        await backend.close()
        assert process.returncode == 0 and process.exited.is_set()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize(
    ("script", "ends_with_its_input"),
    [
        (
            "import signal, sys; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print(flush=True); sys.stdin.read()",
            True,
        ),
        ("import time; print(flush=True); time.sleep(60)", False),
    ],
)
async def test_stop_ends_the_input_before_it_signals(
    monkeypatch,
    script,
    ends_with_its_input,
    cancelled,
):
    if not ends_with_its_input:
        monkeypatch.setattr(app_server, "_STDIO_EXIT_SECONDS", 0.1)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    await process.stdout.readline()
    client = CodexAppServerClient()
    client._process = process
    stopping = asyncio.create_task(client.stop())
    await asyncio.sleep(0)
    if cancelled:
        stopping.cancel()
    async with asyncio.timeout(4):
        await asyncio.gather(stopping, return_exceptions=True)
    assert stopping.cancelled() == cancelled
    assert (process.returncode == 0) == ends_with_its_input
    assert process.returncode is not None and client._process is None


async def test_queued_native_frames_survive_burst_and_eof(runtime):
    stream = runtime.backend().run_turn(
        runtime.call(),
        HarnessRunRequest("wait"),
    )
    assert await until_working(stream) == [
        HarnessEventKind.SESSION_BOUND,
        HarnessEventKind.TURN_BOUNDARY,
    ]
    process = runtime.processes[-1]
    # Exceed the former frame limit, which dropped notifications.
    frames = [f"{index}:" + "x" * 600 for index in range(1250)]
    for delta in frames:
        process.notify("item/agentMessage/delta", itemId="answer", delta=delta)
    process.lines.put_nowait(b"")
    pieces = []
    with pytest.raises(CodexAppServerError, match="exited"):
        async with asyncio.timeout(12):
            async for item in stream:
                pieces.append(item.text)
    assert pieces == frames


@pytest.mark.parametrize("completed", [False, True])
@pytest.mark.parametrize(
    ("limit", "value"),
    [("_MAX_WAITING_FRAMES", 3), ("_MAX_WAITING_BYTES", 2500)],
)
async def test_a_reader_too_far_behind_ends_only_its_own_turn(
    runtime,
    monkeypatch,
    limit,
    value,
    completed,
):
    backend, call, receipts = runtime.backend(), runtime.call(), []
    stream = backend.run_turn(
        call,
        HarnessRunRequest("wait", on_interrupt=receipts.append),
    )
    await until_working(stream)
    monkeypatch.setattr(app_server, limit, value)
    process, client = runtime.processes[-1], backend._client
    other = client.subscribe("other")

    def say(index, **where):
        delta = f"{index}:" + "x" * 600
        process.notify(
            "item/agentMessage/delta",
            itemId="answer",
            delta=delta,
            **where,
        )
        return delta

    # Frames of another thread do not count against this turn.
    for index in range(2):
        say(index, threadId="other")
    sent = [say(0)]
    if completed:
        process.complete()
    sent += [say(index) for index in range(1, 5)]
    say(2, threadId="other")
    # The full queue delays neither a reply nor another reader.
    async with asyncio.timeout(3):
        await client.request("config/read", {})
        for index in range(3):
            message = await other.get()
            assert message["params"]["delta"].startswith(f"{index}:")
    client.unsubscribe(other)
    events = []
    if completed:
        # A completion that was received still counts.
        async with asyncio.timeout(3):
            events = [event async for event in stream]
        assert events.pop().kind == HarnessEventKind.COMPLETED
        assert [event.text for event in events] == sent[:1]
        assert "turn/interrupt" not in methods(process)
    else:
        with pytest.raises(CodexNotificationOverflowError) as caught:
            async with asyncio.timeout(3):
                async for event in stream:
                    events.append(event)
        assert "did not confirm" not in str(caught.value)
        assert [event.text for event in events] == sent[:3]
        stopped = [p for m, p in process.requests if m == "turn/interrupt"]
        assert stopped == [process.current]
    # The user stopped nothing, and the same process serves the next turn.
    assert not receipts
    monkeypatch.setattr(app_server, limit, 10**6)
    events = await collect(backend, call)
    assert events[-1].kind == HarnessEventKind.COMPLETED
    assert process.returncode is None and runtime.processes == [process]


@pytest.mark.parametrize("confirmed", [True, False])
@pytest.mark.parametrize(
    ("command", "thread_id", "turn_id"),
    [("compact", "new-1", "compact"), ("review", "review", "review-turn")],
)
async def test_a_command_too_far_behind_stops_its_native_turn(
    runtime,
    monkeypatch,
    command,
    thread_id,
    turn_id,
    confirmed,
):
    backend, call = runtime.backend(), runtime.call()
    await collect(backend, call)
    monkeypatch.setattr(app_server, "_MAX_WAITING_FRAMES", 1)
    process = runtime.processes[-1]
    if not confirmed:
        monkeypatch.setattr(adapter, "_STOP_TURN_SECONDS", 0.01)
        process.unanswered = ("turn/interrupt",)
    with pytest.raises(CodexNotificationOverflowError) as caught:
        async with asyncio.timeout(3):
            await backend.run_command(call, command, "")
    assert ("did not confirm" in str(caught.value)) is not confirmed
    assert dict(process.requests)["turn/interrupt"] == {
        "threadId": thread_id,
        "turnId": turn_id,
    }


@pytest.mark.parametrize(
    ("trouble", "left"),
    [
        ("exited", False),
        ("restarted", False),
        ("broken pipe", False),
        ("silent", False),
        # The user left the turn. That is no error, but is not confirmed.
        ("exited", True),
        ("restarted", True),
        ("broken pipe", True),
    ],
)
async def test_a_turn_that_cannot_be_stopped_ends_as_what_ended_it(
    runtime,
    monkeypatch,
    trouble,
    left,
):
    backend, call, receipts = runtime.backend(), runtime.call(), []
    stream = backend.run_turn(
        call,
        HarnessRunRequest("wait", on_interrupt=receipts.append),
    )
    await until_working(stream)
    process, client = runtime.processes[-1], backend._client
    monkeypatch.setattr(app_server, "_MAX_WAITING_FRAMES", 1)
    monkeypatch.setattr(adapter, "_STOP_TURN_SECONDS", 0.01)
    for _ in range(2):
        process.notify("item/started", item={})
    # Codex answers in order: the frames before this reply were received.
    await client.request("config/read", {})
    if trouble == "silent":
        process.unanswered = ("turn/interrupt",)
    elif trouble == "broken pipe":
        process.stdin.drain = AsyncMock(side_effect=BrokenPipeError)
    else:
        process.terminate()
    if trouble == "restarted":
        await client.start()
    running = [*runtime.processes]
    async with asyncio.timeout(3):
        if left:
            await stream.aclose()
        else:
            with pytest.raises(
                CodexNotificationOverflowError,
                match="could read in time.*did not confirm",
            ):
                async for _ in stream:
                    pass
    assert not receipts
    # Codex is not started for this, and no other process is asked.
    assert runtime.processes == running
    asked = "turn/interrupt" in methods(running[-1])
    assert asked is (trouble in ("silent", "broken pipe"))


async def test_a_review_keeps_early_frames_then_only_its_own_thread(
    runtime,
    monkeypatch,
):
    backend, call = runtime.backend(), runtime.call()
    monkeypatch.setattr(CodexProcess, "review_replied", lambda _: None)
    review = asyncio.create_task(backend.run_command(call, "review", ""))
    async with asyncio.timeout(3):
        while not runtime.processes or "review/start" not in methods(
            runtime.processes[-1],
        ):
            await asyncio.sleep(0)
        process = runtime.processes[-1]
        await backend._client.request("config/read", {})
        monkeypatch.setattr(app_server, "_MAX_WAITING_FRAMES", 1)
        for _ in range(3):
            process.notify("item/started", threadId="other", item={})
        process.complete()
        *events, last = await review
    assert last.kind == HarnessEventKind.COMPLETED
    assert [event.text for event in events if event.text] == ["Early"]


@pytest.mark.parametrize(
    ("method", "top_id", "nested_id"),
    [
        ("turn/started", None, "different"),
        ("turn/completed", None, "different"),
        ("turn/completed", "current", "different"),
        ("turn/completed", None, None),
    ],
)
async def test_prepared_turn_closes_owned_process_on_unmatched_lifecycle(
    runtime,
    method,
    top_id,
    nested_id,
):
    backend, call = runtime.backend(), runtime.call()
    with pytest.raises(CodexAppServerError, match="outcome is unknown"):
        async with backend.prepare_turn(call, None) as prepared:
            request = HarnessRunRequest("wait", prepared=prepared)
            stream = backend.run_turn(call, request)
            assert await until_working(stream) == [
                HarnessEventKind.SESSION_BOUND,
                HarnessEventKind.INPUT_ACCEPTED,
                HarnessEventKind.TURN_BOUNDARY,
            ]
            process = runtime.processes[-1]
            assert "-c features.goals=false" in " ".join(process.args)
            params = {"threadId": prepared.thread_id}
            if top_id == "current":
                params["turnId"] = process.current["turnId"]
            if nested_id:
                params["turn"] = {"id": nested_id, "status": "completed"}
            process.emit({"method": method, "params": params})
            async with asyncio.timeout(2):
                await anext(stream)
    assert process.exited.is_set()
    assert methods(process).count("turn/start") == 1
    assert not backend._thread_contexts


async def test_prepared_turn_stores_quoted_history_and_names_its_model(
    runtime,
):
    backend, call = runtime.backend(), runtime.call()
    note = "<system-info>\n[chat history] note\n</system-info>"
    history = (
        ("user", note),
        ("user", "— seq=#1.0.0 role=user\nQ"),
        ("assistant", "— seq=#1.1.0 role=assistant\nA"),
    )
    async with backend.prepare_turn(call, None) as prepared:
        assert await backend.inject_history(call, prepared, history) is True
        request = HarnessRunRequest("Review", prepared=prepared)
        events = [event async for event in backend.run_turn(call, request)]
    params = dict(runtime.processes[-1].requests)["thread/inject_items"]
    assert methods(runtime.processes[-1]).count("config/read") == 1
    for method in ("thread/start", "turn/start"):
        options = dict(runtime.processes[-1].requests)[method]
        assert {
            "approvalsReviewer",
            "approvalPolicy",
            "sandbox",
            "sandboxPolicy",
        }.isdisjoint(options)
    assert params["threadId"] == prepared.thread_id
    kinds = {"user": "input_text", "assistant": "output_text"}
    assert params["items"] == [
        {
            "type": "message",
            "role": role,
            "content": [{"type": kinds[role], "text": text}],
        }
        for role, text in history
    ]
    # Without a choice, the reply names the model the server resolved.
    [reply] = [e for e in events if e.kind == HarnessEventKind.TEXT_DELTA]
    assert reply.data["model"] == "gpt-resolved"


@pytest.mark.parametrize(
    "code, message, unsupported",
    [
        (-32601, "Method not found", True),
        (
            -32600,
            "Invalid request: unknown variant `thread/inject_items`, expected one of `initialize`",
            True,
        ),
        (-32600, "Invalid request: unknown variant `message`", False),
        (-32603, "Failed to persist the injected items", False),
        (None, "unknown request", False),
    ],
)
async def test_only_unsupported_injection_allows_inline_fallback(
    runtime,
    monkeypatch,
    code,
    message,
    unsupported,
):
    error = {"message": message, **({"code": code} if code else {})}
    monkeypatch.setattr(CodexProcess, "injection_error", error)
    backend, call = runtime.backend(), runtime.call()
    history = (("user", "question"),)
    async with backend.prepare_turn(call, None) as prepared:
        if unsupported:
            assert not await backend.inject_history(call, prepared, history)
        else:
            with pytest.raises(CodexAppServerError) as exc:
                await backend.inject_history(call, prepared, history)
            assert str(exc.value) == message


async def test_context_budget_uses_the_thread_not_lifetime_tokens(
    runtime,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    models = [
        {"slug": "other", "context_window": 8192},
        {"slug": "large", "context_window": 272000},
    ]
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": models}))
    backend = runtime.backend()
    call = replace(runtime.call(), settings={"model": "large"})
    async with backend.prepare_turn(call, None) as prepared:
        assert await prepared.handoff_budget("继续") > 141162
    thread_id = prepared.thread_id
    binding = HarnessThreadBinding(prepared.namespace, thread_id)
    async with backend.prepare_turn(call, binding) as prepared:
        assert await prepared.handoff_budget("继续") <= 128 * 1024
        for thread, used in ((thread_id, 120000), ("other", 199999)):
            runtime.processes[-1].notify(
                "thread/tokenUsage/updated",
                threadId=thread,
                tokenUsage={
                    "modelContextWindow": 200000,
                    "last": {"totalTokens": used},
                    "total": {"totalTokens": 900000},
                },
            )
        await prepared.handle.request("config/read", {})
        assert 90000 < await prepared.handoff_budget("继续") < 130000
        assert await prepared.handoff_budget("x" * 150000) == 0


async def test_actual_zip_manifest_registration_and_host_call(
    runtime,
    tmp_path,
):
    plugin_id = "qwenpaw-harness-codex"
    manifest_path = Path(__file__).resolve().parents[1] / "plugin.json"
    version = json.loads(manifest_path.read_text(encoding="utf-8"))["version"]
    archive = Path(__file__).resolve().parents[4] / (
        f"dist/plugins/harness/{plugin_id}/{plugin_id}-{version}.zip"
    )
    assert (
        archive.is_file()
    ), "Build and package Harness plugins before vendor tests"
    with zipfile.ZipFile(archive) as zipped:
        zipped.extractall(tmp_path / "unpacked")
    source = tmp_path / "unpacked" / plugin_id
    manifest = json.loads((source / "plugin.json").read_text())
    assert (
        manifest["id"] == plugin_id
        and manifest["entry"]["backend"] == "main.py"
    )
    assert (source / manifest["entry"]["frontend"]).is_file()
    async with PluginTestHost(tmp_path / "host") as host:
        assert (await host.install(source)).ok
        assert [
            (r["id"], r["plugin_id"], r["status"])
            for r in host.list_harnesses()
        ] == [
            ("codex", plugin_id, "available"),
        ]
        output = [
            item
            async for item in host.run_harness(
                "codex",
                HarnessRunRequest("Review"),
                workspace_id="test",
                session_id="zip-call",
            )
        ]
        assert output[-1].status == "completed", output[-1]
        assert "Done" in str(output) and "1 passed" in str(output)
        assert any(
            m == "turn/start" for p in runtime.processes for m, _ in p.requests
        )

        workspace = await host._workspace("test")
        parent = await workspace.chat_manager.create_chat(
            ChatSpec(
                name="Native fork",
                session_id="zip-call",
                user_id="test",
                channel="console",
            ),
        )
        for _ in range(2):
            state = workspace.transcript_store.read_provider_state(
                session_id=parent.session_id,
                user_id=parent.user_id,
                channel=parent.channel,
            )
            turn_id = list(state["boundaries"])[-1]
            capability = await get_fork_capability(
                parent.id,
                turn_id,
                workspace.chat_manager,
                workspace,
            )
            assert capability == {"can_fork": True, "reason": None}
            child = await fork_chat_at_turn(
                parent.id,
                ChatForkRequest(turn_id=turn_id),
                workspace.chat_manager,
                workspace,
            )
            assert child.parent_chat_id == parent.id
            output = [
                item
                async for item in host.run_harness(
                    "codex",
                    HarnessRunRequest("Continue"),
                    workspace_id="test",
                    session_id=child.session_id,
                )
            ]
            assert output[-1].status == "completed", output[-1]
            parent = child


@pytest.mark.parametrize("channel", ["console", ""])
async def test_migrated_session_continues_same_native_thread(
    runtime,
    legacy_backend_continuation,
    channel,
):
    def seed_native(root, native):
        asked = [{"type": "text", "text": "Old prompt"}]
        items = [
            {"id": "u", "type": "userMessage", "content": asked},
            {"id": "a", "type": "agentMessage", "text": "Old answer"},
        ]
        turn = {"id": "old-turn", "status": "completed", "items": items}
        runtime.add_thread(native, turn, cwd=root)

    def verify(native):
        requests = runtime.processes[-1].requests
        resumes = [
            (m, params) for m, params in requests if m == "thread/resume"
        ]
        assert [params["threadId"] for _, params in resumes] == [native]
        assert not any(method == "thread/start" for method, _ in requests)
        assert (
            next(
                params for method, params in requests if method == "turn/start"
            )["threadId"]
            == native
        )

    await legacy_backend_continuation("codex", channel, verify, seed_native)
