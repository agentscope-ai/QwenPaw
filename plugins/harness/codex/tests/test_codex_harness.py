# -*- coding: utf-8 -*-
"""Core Codex protocol scenarios; only the CLI process is replaced."""

import asyncio
import json
import zipfile
import uuid
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from qwenpaw.app.chats.api import (
    ChatForkRequest,
    check_harness_admission,
    fork_chat_at_turn,
    get_fork_capability,
)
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
from plugins.harness.codex.adapter import CodexBackend
from plugins.harness.codex.app_server import (
    CodexAppServerClient,
    CodexAppServerError,
)
from plugins.harness.codex.discovery import (
    resolve_codex_binary_info,
)


def command_event(
    item_id,
    method="item/completed",
    *,
    read_only=False,
    **item,
):
    item = {"id": item_id, "type": "commandExecution", **item}
    return CodexBackend._convert_notification(
        {"method": method, "params": {"item": item}},
        read_only=read_only,
    )


def test_declines_and_unknown_endings_keep_what_codex_reported():
    for read_only in (True, False):
        event = command_event("tool", status="declined", read_only=read_only)
        assert event.data["status"] == "declined"
        assert event.data.get("read_only", False) is read_only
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
            ("turn/completed", {"turn": {"status": "failed", "error": error}}),
        ):
            event = CodexBackend._convert_notification(
                {"method": method, "params": params},
            )
            assert event.kind == HarnessEventKind.ERROR
            assert event.data.get("failure") == failure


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
    reviewer_override = None

    def __init__(self, args, environment, threads=None):
        self.threads = {} if threads is None else threads
        self.args, self.environment = args, environment
        self.requests, self.decisions = [], []
        self.lines, self.exited = asyncio.Queue(), asyncio.Event()
        self.returncode, self.stderr, self.counter = None, None, 0
        self.current = {}
        self.stdout = SimpleNamespace(readline=self.lines.get)
        self.stdin = SimpleNamespace(write=self.write, drain=AsyncMock())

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
        if "id" not in message:
            return
        response = {}
        thread = self.threads.get(params.get("threadId"))
        if method == "initialize":
            response = {"userAgent": "QwenPaw/0.177.3 (Linux) test"}
        elif method == "thread/inject_items" and self.injection_error:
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
            if params.get("ephemeral"):
                response.update(
                    sandbox={"type": "readOnly"},
                    approvalPolicy="on-request",
                )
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
        if method == "turn/start":
            self.start_turn(params["input"][0]["text"])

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


async def collect(backend, call, prompt="Continue", attachments=()):
    request = HarnessRunRequest(prompt, attachments)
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


def test_codex_auto_discovery_uses_local_cli_before_optional_sdk(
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
    assert status.runtime_version == "0.177.3"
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
    await collect(backend, replace(call, settings=settings), "Review")
    [process] = runtime.processes
    assert dict(process.requests)["turn/start"].get("effort") == sent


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


def test_policy_overrides_follow_current_catalog_and_do_not_forward_empty_grants():
    from plugins.harness.codex.projection import project_runtime

    server = HarnessMCPServerDefinition(
        "project",
        "Project",
        "streamable_http",
        url="http://localhost/mcp",
        headers={"Authorization": "fixture-secret"},
        default_policy="allow",
        tool_policies={"merge": "deny", "comment": "ask"},
    )

    def project(**changes):
        servers = (replace(server, **changes),)
        result = project_runtime(
            HarnessRuntimeCapabilities(mcp_servers=servers),
        )
        overrides = {
            value.removeprefix("mcp_servers.project.")
            for value in result.config_overrides
        }
        return overrides, result.environment

    broad, _ = project()
    assert 'disabled_tools=["merge"]' in broad
    assert 'tools.comment.approval_mode="prompt"' in broad
    narrowed, _ = project(tools=("review",), tool_policies={"review": "allow"})
    assert 'enabled_tools=["review"]' in narrowed
    empty, environment = project(tools=())
    assert "enabled=false" in empty and environment == {}


async def test_old_chat_requires_matching_mapping_workspace_and_native_tip(
    runtime,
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
        assert methods(runtime.processes[-1]).count("thread/resume") == 1
    for wrong_call, wrong_binding, reason in (
        (runtime.call("bob"), binding, "mapping"),
        (replace(call, cwd=call.cwd / "different"), binding, "project"),
        (call, replace(binding, receipt="stale"), "history"),
    ):
        with pytest.raises(CodexAppServerError, match=reason):
            await backend.verify_thread(wrong_call, binding=wrong_binding)
    for process in runtime.processes:
        assert not {"thread/start", "turn/start"} & set(methods(process))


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
    workspace = SimpleNamespace(
        config=object(),
        chat_harness=AsyncMock(return_value="codex"),
        harness_project=AsyncMock(return_value=call.cwd),
        transcript_store=store,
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
    # The call context carries the identity a saved chat has.
    chat = SimpleNamespace(
        meta={},
        session_id=call.session_id,
        user_id=call.user_id,
        channel=call.channel,
    )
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


async def test_approval_requests_show_what_decides_their_reach(runtime):
    backend = runtime.backend()
    asked = AsyncMock(return_value="rejected")
    call = runtime.call(_request_approval=asked)
    backend._thread_contexts["thread"] = call
    network = {"host": "example.org", "protocol": "https"}
    for method, request, severity, shown in (
        # Nothing is said of a command that was not given. An empty one is
        # shown, as an empty set of permissions is.
        (
            "fileChange",
            {},
            "medium",
            {"scope": None, "kind": None, "command": None},
        ),
        ("commandExecution", {"command": ""}, "high", {"command": ""}),
        ("permissions", {"permissions": {}}, "high", {"permissions": {}}),
        # Codex may keep a granted root for the rest of the session.
        (
            "fileChange",
            {"grantRoot": "/srv"},
            "high",
            {"grant_root": "/srv", "scope": "session"},
        ),
        (
            "commandExecution",
            {"networkApprovalContext": network},
            "high",
            # A server from before kinds only asks about commands.
            {"network": network, "scope": None, "kind": "command"},
        ),
        *(
            ("commandExecution", {"kind": kind}, "high", {"kind": kind})
            for kind in ("command", "writeStdin", "humanCommand")
        ),
        (
            "permissions",
            {"permissions": {"network": {}}},
            "high",
            {"scope": "turn", "kind": None},
        ),
    ):
        params = {"threadId": "thread", "itemId": "item", **request}
        answer = await backend._handle_server_request(
            {"method": f"item/{method}/requestApproval", "params": params},
        )
        summary = asked.await_args.args[0]
        assert shown.items() <= summary.parameters.items()
        assert summary.severity == severity
        # What the request is about never changes what a refusal sends back.
        if method != "permissions":
            assert answer == {"decision": "decline"}


async def test_native_permission_preview_has_no_turn(runtime):
    backend = runtime.backend()
    call = runtime.call()
    assert await backend.preview_approval(call) == "read-only"
    process = runtime.processes[-1]
    params = dict(process.requests)["thread/start"]
    assert params["ephemeral"] is True and params["cwd"] == str(call.cwd)
    assert {"approvalPolicy", "sandbox", "approvalsReviewer"}.isdisjoint(
        params,
    )
    assert not {"turn/start", "thread/resume"} & set(methods(process))
    assert process.returncode is not None and not backend._threads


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
        "ask": ("workspaceWrite", "on-request", "user"),
        "auto": ("workspaceWrite", "on-request", "auto_review"),
        "full-access": ("dangerFullAccess", "never", "user"),
    }
    assert list(presets) == list(expected)
    binding = None
    for preset in ("auto", "ask", "full-access"):
        sandbox, policy, reviewer = expected[preset]
        call = replace(call, settings=presets[preset].settings)
        async with backend.prepare_turn(call, binding) as prepared:
            prompt = "approve" if preset == "ask" else "ok"
            request = HarnessRunRequest(prompt, prepared=prepared)
            events = [e async for e in backend.run_turn(call, request)]
            assert events[-1].kind == HarnessEventKind.COMPLETED
            requests = dict(runtime.processes[-1].requests)
            thread = requests["thread/resume" if binding else "thread/start"]
            turn = requests["turn/start"]
            assert turn["sandboxPolicy"]["type"] == sandbox
            for params in (thread, turn):
                assert params["approvalPolicy"] == policy
                assert params["approvalsReviewer"] == reviewer
            binding = HarnessThreadBinding(
                prepared.namespace,
                prepared.thread_id,
                runtime.processes[-1].current["turnId"],
            )
    # Even during auto review, a request sent to the client needs a human.
    call = replace(call, settings=presets["auto"].settings)
    await collect(backend, call, "approve")
    assert approve.await_count == 2
    call = replace(call, settings={"sandbox": "read-only"})
    await collect(backend, call, "approve")
    decisions = [d["decision"] for p in runtime.processes for d in p.decisions]
    assert decisions == ["accept", "accept", "decline"]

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
