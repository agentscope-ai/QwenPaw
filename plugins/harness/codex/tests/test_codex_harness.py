# -*- coding: utf-8 -*-
"""Core Codex protocol scenarios; only the CLI process is replaced."""

import asyncio
import json
import zipfile
import uuid
from dataclasses import replace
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


def test_command_receipts_remain_distinct_through_public_history():
    from qwenpaw.app.chats.harness_history import _public_value
    from qwenpaw.runtime.backends.streaming import ToolStream
    from qwenpaw.schemas import AgentResponse

    tools = ToolStream(AgentResponse())

    def item(item_id, method, **fields):
        return CodexBackend._convert_notification(
            {
                "method": method,
                "params": {
                    "item": {
                        "id": item_id,
                        "type": "commandExecution",
                        **fields,
                    }
                },
            }
        )

    for key in ("snapshot", "stream", "empty", "missing"):
        tools.start(item(key, "item/started"))
    for key, delta in (
        ("stream", "one"),
        ("snapshot", "two"),
        ("stream", "!"),
    ):
        tools.progress(
            CodexBackend._convert_notification(
                {
                    "method": "item/commandExecution/outputDelta",
                    "params": {"itemId": key, "delta": delta},
                }
            )
        )
    for key, fields, output, evidence in (
        ("empty", {"aggregatedOutput": ""}, "", "reported"),
        ("stream", {"aggregatedOutput": None}, "one!", "streamed"),
        ("snapshot", {"aggregatedOutput": "two!"}, "two!", "reported"),
        ("missing", {}, None, "unverified"),
    ):
        _, message = tools.complete(item(key, "item/completed", **fields))
        public = _public_value(message.content[0].model_dump_json(), "tool")["tool"]
        assert (
            public["call_id"],
            public["output"],
            public["output_evidence"],
        ) == (
            key,
            output,
            evidence,
        )


class CodexProcess:
    """JSON lines at the process boundary, consumed by the real RPC client."""

    injection_error = None

    def __init__(self, args, environment, threads=None):
        self.threads = threads if threads is not None else {}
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

    @staticmethod
    def historical_thread():
        user = {
            "id": "u",
            "type": "userMessage",
            "content": [{"type": "text", "text": "Old prompt"}],
        }
        answer = {"id": "a", "type": "agentMessage", "text": "Old answer"}
        return {
            "turns": [
                {
                    "id": "historical-turn",
                    "status": "completed",
                    "items": [user, answer],
                },
            ],
        }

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
        if method == "initialize":
            response = {"userAgent": "QwenPaw/0.177.3 (Linux) test"}
        elif method == "account/read":
            response = {
                "account": {
                    "type": "chatgpt",
                    "email": "a@example.test",
                    "accessToken": "private",
                },
            }
        elif method == "account/login/start":
            response = {"authUrl": "https://login.example.test"}
        elif method == "model/list":
            response = {"data": [{"model": "gpt-test"}]}
        elif method == "skills/list":
            response = {
                "data": [{"skills": [{"name": "docs", "scope": "user"}]}],
            }
        elif method == "thread/start":
            self.counter = len(self.threads) + 1
            response = {
                "thread": {
                    "id": f"new-{self.counter}",
                    "cwd": params["cwd"],
                    "turns": [],
                }
            }
            self.threads[response["thread"]["id"]] = response["thread"]
        elif method == "thread/fork":
            thread_id = "native-" + uuid.uuid4().hex
            source = self.threads.get(params["threadId"])
            turns = []
            if source:
                tip = next(
                    i
                    for i, t in enumerate(source["turns"])
                    if t["id"] == params["lastTurnId"]
                )
                turns = list(source["turns"][: tip + 1])
            child = {"id": thread_id, "cwd": params["cwd"], "turns": turns}
            self.threads[thread_id] = child
            response = {"thread": child}
        elif (
            method in {"thread/read", "thread/resume"}
            and params["threadId"] in self.threads
        ):
            response = {"thread": self.threads[params["threadId"]]}
        elif method == "thread/resume":
            response = {"thread": {"id": params["threadId"]}}
        elif method == "thread/read":
            response = {"thread": self.historical_thread()}
        elif method == "thread/inject_items" and self.injection_error:
            self.emit({"id": message["id"], "error": self.injection_error})
            return
        elif method == "turn/start":
            self.previous_turn = self.current.get("turnId", "old-turn")
            self.current = {
                "threadId": params["threadId"],
                "turnId": f"turn-{len(self.requests)}",
            }
            if params["threadId"] in self.threads:
                self.threads[params["threadId"]]["turns"].append(
                    {
                        "id": self.current["turnId"],
                        "status": "inProgress",
                        "items": [
                            {"type": "userMessage", "content": params["input"]}
                        ],
                    }
                )
            response = {"turn": {"id": self.current["turnId"]}}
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
    processes, backends = [], []
    threads = {}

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
        threads=threads,
        binary=binary,
    )
    for value in backends:
        await value.close()


async def collect(backend, call, prompt="Continue", attachments=()):
    request = HarnessRunRequest(prompt, attachments)
    async with asyncio.timeout(3):
        return [event async for event in backend.run_turn(call, request)]


def test_codex_auto_discovery_uses_local_cli_before_optional_sdk(
    tmp_path, monkeypatch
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
    options = dict(
        environ=env,
        install_candidates=[(standalone, "standalone")],
    )
    assert resolve_codex_binary_info(**options).path == local
    env["CODEX_BINARY"] = str(standalone)
    assert resolve_codex_binary_info(**options).source == "environment"
    assert resolve_codex_binary_info(str(local), **options).path == local
    assert resolve_codex_binary_info(str(tmp_path / "bad"), **options) is None
    env["CODEX_BINARY"] = str(tmp_path / "bad")
    assert resolve_codex_binary_info(**options) is None
    del env["CODEX_BINARY"]
    local.unlink()
    assert resolve_codex_binary_info(**options).source == "standalone"
    lookup.assert_not_called()
    standalone.unlink()
    assert resolve_codex_binary_info(**options).source == "python-sdk"
    lookup.assert_called_once_with()
    sdk.unlink()
    assert resolve_codex_binary_info(**options) is None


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
    assert [model.id for model in models] == ["gpt-test"]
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

    def project(value):
        return project_runtime(
            HarnessRuntimeCapabilities(mcp_servers=(value,))
        )

    broad = project(server)
    assert (
        'mcp_servers.project.disabled_tools=["merge"]'
        in broad.config_overrides
    )
    assert (
        'mcp_servers.project.tools.comment.approval_mode="prompt"'
        in broad.config_overrides
    )
    updated = project(
        replace(server, tools=("review",), tool_policies={"review": "allow"})
    )
    assert (
        'mcp_servers.project.enabled_tools=["review"]'
        in updated.config_overrides
    )
    empty = project(replace(server, tools=()))
    assert "mcp_servers.project.enabled=false" in empty.config_overrides
    assert empty.environment == {}


async def test_old_chat_requires_matching_mapping_workspace_and_native_tip(runtime):
    call = runtime.call()
    old = runtime.context.workspace_dir / "harnesses" / "codex_sessions.json"
    old.parent.mkdir()
    old.write_text(json.dumps({json.dumps(["alice", "console", "chat"]): "old"}))
    backend = runtime.backend()
    binding = HarnessThreadBinding(None, "old", "last", legacy=True)
    # Supply the native thread returned by app-server, independently of host state.
    await backend.status(call)
    runtime.processes[-1].threads["old"] = {
        "id": "old", "cwd": str(call.cwd), "turns": [{"id": "last", "status": "completed"}],
    }
    await backend.verify_thread(call, binding=binding)
    async with backend.prepare_turn(call, binding) as prepared:
        assert prepared.thread_id == "old" and prepared.namespace is None
        methods = [method for method, _ in runtime.processes[-1].requests]
        assert methods.count("thread/resume") == 1
        assert "thread/start" not in methods and "turn/start" not in methods
    for wrong_call, wrong_binding, reason in (
        (runtime.call("bob"), binding, "mapping"),
        (replace(call, cwd=call.cwd / "different"), binding, "project"),
        (call, replace(binding, receipt="stale"), "history"),
    ):
        with pytest.raises(CodexAppServerError, match=reason):
            await backend.verify_thread(wrong_call, binding=wrong_binding)
        methods = [method for method, _ in runtime.processes[-1].requests]
        assert "thread/start" not in methods and "turn/start" not in methods


async def test_account_change_blocks_chat_admission_before_dispatch(
    tmp_path, monkeypatch
):
    from plugins.harness.codex import adapter as adapter_module
    from qwenpaw.runtime.backends import execution as execution_module

    context = SimpleNamespace(
        cwd=tmp_path, session_id="chat", user_id="alice", channel="console"
    )
    backend = CodexBackend(
        SimpleNamespace(state_dir=tmp_path),
        client=SimpleNamespace(set_server_request_handler=Mock()),
    )
    native_id = "bound-thread"
    account = {"type": "chatgpt", "email": "a@example.test"}
    namespace = backend._account_namespace(account, {})

    async def rpc(method, params):
        if method == "account/read":
            return {"account": account}
        if method == "config/read":
            return {"config": {}}
        if method == "thread/read":
            assert params == {"threadId": native_id, "includeTurns": True}
            return {
                "thread": {
                    "id": native_id,
                    "cwd": str(context.cwd),
                    "turns": [{"id": "last-turn", "status": "completed"}],
                },
            }
        pytest.fail(f"Unexpected Codex method {method}")

    client = SimpleNamespace(
        start=AsyncMock(), stop=AsyncMock(), request=AsyncMock(side_effect=rpc)
    )
    monkeypatch.setattr(
        adapter_module, "CodexAppServerClient", lambda **kwargs: client
    )
    from qwenpaw.app.chats.harness_session import HarnessResumeState

    state = HarnessResumeState(
        binding={
            "external_session_id": native_id,
            "namespace": namespace,
            "cwd": str(context.cwd),
        },
        receipt="last-turn",
        revision="test-revision",
    )
    descriptor = SimpleNamespace(
        status="available",
        capabilities=SimpleNamespace(
            session_handoff=True, verified_resume=True, approval_presets=(),
        ),
    )
    sent = AsyncMock()
    workspace = SimpleNamespace(
        config=object(),
        chat_harness=AsyncMock(return_value="codex"),
        harness_project=AsyncMock(return_value=context.cwd),
        transcript_store=SimpleNamespace(
            harness_resume_state=lambda **kwargs: state, record_delivery=sent
        ),
    )
    execution = execution_module.BackendExecution(
        context.cwd,
        workspace=workspace,
        registry=SimpleNamespace(describe=lambda _: descriptor),
    )

    async def verify(harness, operation, *, cwd, binding, **identity):
        assert (harness, operation) == ("codex", "verify_thread")
        assert identity["session_id"] == context.session_id
        assert cwd == context.cwd
        await backend.verify_thread(context, binding=binding)

    async def read_test_state(operation, **kwargs):
        return operation(**kwargs)

    monkeypatch.setattr(execution_module, "run_sync_io", read_test_state)
    monkeypatch.setattr(execution, "call", verify)
    workspace.backend_runtime = execution
    chat = SimpleNamespace(
        meta={},
        session_id=context.session_id,
        user_id=context.user_id,
        channel=context.channel,
    )
    assert (await check_harness_admission(workspace, chat))["issue"] is None

    client.request.reset_mock()
    account = {"type": "chatgpt", "email": "b@example.test"}
    result = await check_harness_admission(workspace, chat)
    assert result["issue"]["code"] == "harness_resume_unverified"
    assert result["issue"]["replacement"] == {
        "revision": "test-revision",
        "project": str(context.cwd),
    }
    assert [call.args[0] for call in client.request.call_args_list] == [
        "account/read",
        "config/read",
    ]
    sent.assert_not_called()


async def test_unsent_upstream_fork_verifies_parent_before_saving_child(runtime):
    call = runtime.call()
    backend = runtime.backend()
    await backend.status(call)
    child = {
        "id": "child",
        "cwd": str(call.cwd),
        "turns": [{"id": "inherited", "status": "completed"}],
        "forkedFromId": "parent",
    }
    runtime.processes[-1].threads["child"] = child
    binding = HarnessThreadBinding(
        None, "child", "inherited", legacy=True, legacy_fork_parent="parent"
    )
    saved = runtime.context.state_dir / "codex_sessions.json"
    with pytest.raises(CodexAppServerError, match="fork parent"):
        await backend.verify_thread(
            call, binding=replace(binding, legacy_fork_parent="other")
        )
    await backend.verify_thread(call, binding=binding)
    assert not saved.exists()
    async with backend.prepare_turn(call, binding) as prepared:
        assert prepared.thread_id == "child"
    assert json.loads(saved.read_text()) == {
        json.dumps(["alice", "console", "chat"]): "child"
    }
    assert all(
        name not in {"thread/start", "turn/start"}
        for proc in runtime.processes for name, _ in proc.requests
    )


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
    checked = [method for method, _ in runtime.processes[-1].requests]
    assert "thread/read" in checked
    assert not {"turn/start", "thread/resume", "thread/start"}.intersection(
        checked
    )
    with pytest.raises(CodexAppServerError, match="history no longer matches"):
        await second.verify_thread(
            call,
            binding=HarnessThreadBinding(
                managed.namespace, managed.thread_id, "stale"
            ),
        )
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


async def test_read_only_cannot_be_elevated_by_native_approval(runtime):
    approve = AsyncMock(return_value="approved")
    call = runtime.call(_request_approval=approve)
    call.settings["sandbox"] = "read-only"
    await collect(runtime.backend(), call, "approve")
    assert runtime.processes[-1].decisions == [{"decision": "decline"}]
    approve.assert_not_awaited()


async def test_cancel_then_continue_and_close_reaps_client(runtime):
    backend, call = runtime.backend(), runtime.call()
    ready = asyncio.Event()

    async def consume():
        async for event in backend.run_turn(call, HarnessRunRequest("wait")):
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
    from plugins.harness.codex.app_server import CodexAppServerError

    backend, call = runtime.backend(), runtime.call()
    stream = backend.run_turn(call, HarnessRunRequest("wait"))
    assert (await anext(stream)).kind == HarnessEventKind.SESSION_BOUND
    assert (await anext(stream)).kind == HarnessEventKind.TURN_BOUNDARY
    assert (await anext(stream)).text == "Working"
    process = runtime.processes[-1]
    # Exceed both the former frame count and the in-memory spill threshold.
    for index in range(1250):
        process.notify(
            "item/agentMessage/delta",
            itemId="answer",
            delta=f"{index}:" + "x" * 600,
        )
    process.lines.put_nowait(b"")
    pieces = []
    with pytest.raises(CodexAppServerError, match="exited"):
        async with asyncio.timeout(12):
            async for item in stream:
                pieces.append(item.text)
    assert pieces == [f"{index}:" + "x" * 600 for index in range(1250)]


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
    runtime, method, top_id, nested_id
):
    backend, call = runtime.backend(), runtime.call()
    with pytest.raises(CodexAppServerError, match="outcome is unknown"):
        async with backend.prepare_turn(call, None) as prepared:
            stream = backend.run_turn(call, HarnessRunRequest("wait", prepared=prepared))
            assert (await anext(stream)).kind == HarnessEventKind.SESSION_BOUND
            assert (await anext(stream)).kind == HarnessEventKind.INPUT_ACCEPTED
            assert (await anext(stream)).kind == HarnessEventKind.TURN_BOUNDARY
            assert (await anext(stream)).text == "Working"
            process = runtime.processes[-1]
            assert any(
                process.args[index : index + 2] == ("-c", "features.goals=false")
                for index in range(len(process.args) - 1)
            )
            params = {"threadId": prepared.thread_id}
            if top_id == "current":
                params["turnId"] = process.current["turnId"]
            if nested_id:
                params["turn"] = {"id": nested_id, "status": "completed"}
            process.emit({"method": method, "params": params})
            async with asyncio.timeout(2):
                await anext(stream)
    assert process.exited.is_set()
    assert sum(name == "turn/start" for name, _ in process.requests) == 1
    assert not backend._thread_contexts


async def test_quoted_history_is_written_as_thread_items(runtime):
    backend, call = runtime.backend(), runtime.call()
    history = (
        ("user", "<system-info>\n[chat history] note\n</system-info>"),
        ("user", "— seq=#1.0.0 role=user\nQ"),
        ("assistant", "— seq=#1.1.0 role=assistant\nA"),
    )
    async with backend.prepare_turn(call, None) as prepared:
        assert await backend.inject_history(call, prepared, history) is True
        process = runtime.processes[-1]
        [(method, params)] = [r for r in process.requests if r[0] == "thread/inject_items"]
        assert params["threadId"] == prepared.thread_id
        assert [(i["type"], i["role"], i["content"]) for i in params["items"]] == [
            ("message", "user", [{"type": "input_text", "text": history[0][1]}]),
            ("message", "user", [{"type": "input_text", "text": history[1][1]}]),
            ("message", "assistant", [{"type": "output_text", "text": history[2][1]}]),
        ]


@pytest.mark.parametrize(
    "code, message, unsupported",
    [
        (-32601, "Method not found", True),
        (-32600, "Invalid request: unknown variant `thread/inject_items`, expected one of `initialize`", True),
        (-32600, "Invalid request: unknown variant `message`, expected item", False),
        (-32602, "Invalid params", False),
        (-32603, "Failed to persist the injected items", False),
        (None, "unknown request", False),
    ],
)
async def test_only_unsupported_injection_allows_inline_fallback(
    runtime, monkeypatch, code, message, unsupported
):
    error = {"message": message}
    if code is not None:
        error["code"] = code
    monkeypatch.setattr(CodexProcess, "injection_error", error)
    backend, call = runtime.backend(), runtime.call()
    async with backend.prepare_turn(call, None) as prepared:
        attempt = backend.inject_history(call, prepared, (("user", "question"),))
        if unsupported:
            assert await attempt is False
        else:
            with pytest.raises(CodexAppServerError) as exc:
                await attempt
            assert str(exc.value) == message


async def test_context_budget_uses_the_thread_not_lifetime_tokens(
    runtime, tmp_path, monkeypatch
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
        tid = prepared.thread_id
        namespace = prepared.namespace
    binding = HarnessThreadBinding(namespace, tid)
    async with backend.prepare_turn(call, binding) as prepared:
        assert await prepared.handoff_budget("继续") <= 128 * 1024
        process = runtime.processes[-1]
        for thread, used in ((tid, 120000), ("other", 199999)):
            process.notify(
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


async def test_unknown_codex_terminal_preserves_uncertainty(runtime):
    backend = runtime.backend()
    stream = backend.run_turn(runtime.call(), HarnessRunRequest("wait"))
    assert (await anext(stream)).kind == HarnessEventKind.SESSION_BOUND
    assert (await anext(stream)).kind == HarnessEventKind.TURN_BOUNDARY
    assert (await anext(stream)).text == "Working"
    process = runtime.processes[-1]
    process.notify(
        "turn/completed",
        turn={"id": process.current["turnId"], "status": "new-vendor-state"},
    )
    tail = [e async for e in stream]
    assert len(tail) == 1 and tail[0].kind == HarnessEventKind.ERROR
    assert tail[0].data.get("terminal") is not True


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
        runtime.threads[native] = {
            "id": native,
            "cwd": str(root),
            **CodexProcess.historical_thread(),
        }

    def verify(native):
        requests = runtime.processes[-1].requests
        assert [
            params["threadId"]
            for method, params in requests
            if method == "thread/resume"
        ] == [native]
        assert not any(method == "thread/start" for method, _ in requests)
        assert (
            next(
                params for method, params in requests if method == "turn/start"
            )["threadId"]
            == native
        )

    await legacy_backend_continuation("codex", channel, verify, seed_native)
