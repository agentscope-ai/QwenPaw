# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Check the same permission choice at selection, submission and dispatch."""

from contextlib import closing
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from qwenpaw.app.chats.api import (
    HarnessSwitchPreview,
    SessionBackendUpdate,
    check_harness_admission,
    get_chat_harness,
    get_harness_admission,
    preview_chat_harness,
    set_chat_harness,
)
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.routers import console
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.plugins.harnesses import (
    HarnessApprovalPreset,
    HarnessCapabilities,
    HarnessSpec,
)
from qwenpaw.runtime.backends.approval import resolve_approval
from qwenpaw.runtime.backends.execution import BackendExecution
from qwenpaw.schemas import AgentRequest
from tests.unit.app.harness_chat import CHAT, HarnessChat


@pytest.fixture
def specs():
    root = Path(__file__).resolve().parents[4] / "plugins" / "harness"
    registered = {}
    plugin = run_path(str(root / "codex" / "main.py"))["Plugin"]()
    plugin.register(
        SimpleNamespace(
            register_harness=lambda spec: registered.update({spec.id: spec}),
        ),
    )
    registered["reviewer"] = HarnessSpec(
        id="reviewer",
        label="Reviewer",
        create=lambda *_: pytest.fail(
            "Permission previews must not launch a plugin",
        ),
        capabilities=HarnessCapabilities(
            session_handoff=True,
            verified_resume=True,
            approval_presets=tuple(
                HarnessApprovalPreset(
                    mode,
                    mode,
                    mode=mode,
                    is_default=mode == "ask",
                    settings={"permission_mode": mode},
                )
                for mode in ("ask", "read-only")
            ),
        ),
    )
    return registered


def test_partial_agent_settings_custom_values_and_menu_order(specs):
    presets = specs["codex"].capabilities.approval_presets[::-1]
    settings = {"model": "other"}
    profile = SimpleNamespace(
        backend="qwenpaw",
        other_backend_settings={"codex": settings},
    )

    def resolve():
        return resolve_approval(profile, "codex", presets)

    assert resolve().key == "ask"
    settings["sandbox"] = "read-only"
    assert resolve().key == "read-only"
    settings["approval_policy"] = "never"
    custom = resolve().key
    assert custom.startswith("custom:")
    settings["model"] = "new"
    assert resolve().accepts(custom, presets)
    settings["approval_policy"] = "on-failure"
    assert not resolve().accepts(custom, presets)


class SavedChat:
    """One console chat, reached through the same routes as the browser."""

    def __init__(self, workspace, chat_id):
        self.workspace, self.id = workspace, chat_id

    async def view(self):
        return await get_chat_harness(self.id, self.workspace)

    async def preview(self, target, **draft):
        draft = {"chat_id": self.id, "source": "stale", **draft}
        body = HarnessSwitchPreview(target=target, **draft)
        return await preview_chat_harness(body, self.workspace)

    async def save(self, target, **update):
        body = SessionBackendUpdate(backend_id=target, **update)
        return await set_chat_harness(self.id, body, self.workspace)

    async def choose(self, target, **settings):
        update = {"settings": settings}
        if (await self.view())["effective_harness"] != target:
            plan = await self.preview(target)
            update["expected_switch"] = plan["expected_switch"]
        return await self.save(target, **update)

    async def admit(self, approval, **expected):
        return await check_harness_admission(
            self.workspace,
            await self.workspace.chat_manager.get_chat(self.id),
            expected_approval=approval,
            **expected,
        )

    async def dispatch(self, **context):
        request = AgentRequest(**CHAT, input=[], request_context=context)
        return [s async for s in self.workspace._stream_query(request)]


@pytest.fixture
async def chat(tmp_path, monkeypatch, specs):
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    saved = await manager.create_chat(ChatSpec(**CHAT, name="test"))
    workspace = Workspace("test", str(tmp_path))
    workspace._service_manager.services.update(chat_manager=manager)
    workspace._config = SimpleNamespace(
        backend="codex",
        backend_settings={"sandbox": "read-only"},
    )
    monkeypatch.setattr(
        "qwenpaw.app.workspace.workspace.load_agent_config_async",
        AsyncMock(return_value=workspace.config),
    )
    registry = SimpleNamespace(
        require=lambda name: SimpleNamespace(spec=specs[name]),
        describe=lambda name: SimpleNamespace(
            status="available",
            capabilities=specs[name].capabilities,
        ),
    )
    workspace._backend_runtime = BackendExecution(tmp_path, registry=registry)
    workspace.harness_project = AsyncMock(return_value=tmp_path)
    return SavedChat(workspace, saved.id)


async def test_old_browser_permission_can_only_restrict_a_chat(chat):
    async def migrate(preset):
        return await chat.save(
            "codex",
            preferences_only=True,
            settings={"approval_preset": preset},
            migrate_approval=True,
        )

    before = await chat.view()
    assert await migrate("full-access") == before
    chat.workspace.config.backend_settings = {}
    assert (await chat.view())["effective_approval"] == "ask"
    restored = await migrate("read-only")
    assert restored["backend_id"] is None
    assert restored["approval_mode"] == "read-only"
    assert await migrate("full-access") == restored
    # A late migration must not undo a more recent explicit selection.
    changed = await chat.choose("codex", approval_preset="ask")
    assert await migrate("read-only") == changed


async def test_switch_previews_the_gap_until_the_target_catches_up(
    chat,
    tmp_path,
):
    async def needs_handoff(harness):
        return (await chat.choose(harness))["needs_handoff"]

    history = HarnessChat(tmp_path)
    services = chat.workspace._service_manager.services
    services.update(transcript_store=history.catalog)
    with closing(history.catalog):
        assert not await needs_handoff("qwenpaw")
        history.write("one", "qwenpaw")
        # Selecting a Harness without sending must not advance its coverage.
        for _ in range(2):
            assert await needs_handoff("codex")
            assert not await needs_handoff("qwenpaw")
        history.write("two", "codex")
        assert (await chat.view())["needs_handoff"]
        assert not await needs_handoff("codex")


@pytest.mark.parametrize(
    "source,preset,target,result,confirm,reset",
    [
        ("codex", "ask", "reviewer", "ask", False, False),
        ("reviewer", "ask", "codex", "supervised", False, False),
        ("codex", "read-only", "reviewer", "read-only", False, False),
        ("codex", "read-only", "qwenpaw", None, True, True),
        ("codex", None, "reviewer", "ask", True, False),
        ("qwenpaw", None, "codex", "read-only", False, False),
        ("qwenpaw", None, "reviewer", "ask", False, False),
        ("qwenpaw", "JEV", "codex", "read-only", True, True),
        ("qwenpaw", "SMART", "codex", "read-only", True, True),
    ],
)
async def test_preview_matches_draft_and_saved_switch_without_running_a_plugin(
    chat,
    source,
    preset,
    target,
    result,
    confirm,
    reset,
):
    view = await chat.choose(source)
    if preset:
        view = await chat.choose(source, approval_preset=preset)
    launch = chat.workspace.backend_runtime.call = AsyncMock()
    plan = await chat.preview(
        target,
        chat_id=None,
        source=source,
        chat_mode=view["approval_mode"],
        draft_presets={source: preset} if preset else {},
    )
    # Persisted choices, even on another tab, override all draft input.
    assert await chat.preview(target, chat_mode="full-access") == plan
    assert await chat.view() == view
    assert plan["requires_confirmation"] is confirm
    assert plan["reset"] is reset
    assert plan["expected_switch"]["target_approval"] == result
    switched = await chat.save(
        target,
        expected_switch=plan["expected_switch"],
        settings={"approval_preset": None} if reset else None,
    )
    assert switched["effective_approval"] == result
    launch.assert_not_awaited()


@pytest.mark.parametrize(
    "native, codex, mode",
    [
        ("STRICT", "supervised", "ask"),
        ("EDITS", "ask", "workspace-ask"),
        ("AUTO", "auto", "auto"),
        ("OFF", "full-access", "full-access"),
    ],
)
async def test_chat_permission_round_trip(
    chat,
    native,
    codex,
    mode,
    monkeypatch,
):
    # A new choice replaces the one saved for another Harness.
    await chat.choose("codex", approval_preset="full-access")
    await chat.choose("qwenpaw")
    view = await chat.choose("qwenpaw", approval_preset=native)
    assert view["approval_mode"] == mode
    for target, expected in (("codex", codex), ("qwenpaw", native)):
        plan = await chat.preview(target)
        assert not plan["requires_confirmation"] and not plan["reset"]
        view = await chat.choose(target)
        assert view["effective_approval"] == expected
        assert view["approval_mode"] == mode

    async def run(self, request):
        yield request.request_context["approval_level"]

    monkeypatch.setattr("qwenpaw.app.workspace.workspace.Runtime.run", run)
    context = {"expected_approval": native, "approval_level": "OFF"}
    assert await chat.dispatch(**context) == [native]
    if native != "OFF":
        await chat.choose("qwenpaw", approval_preset="OFF")
        with pytest.raises(ValueError, match="permissions changed"):
            await chat.dispatch(**context)


async def test_switch_and_reset_require_the_confirmed_chat_permissions(chat):
    view = await chat.view()
    assert view["effective_approval"] == "read-only"
    assert not view["settings"] and not view["approval_mode"]
    view = await chat.choose("codex", approval_preset="read-only")
    current = (await chat.preview("qwenpaw"))["expected_switch"]
    assert current == {
        "source": "codex",
        "source_approval": "read-only",
        "chat_mode": "read-only",
        "target": "qwenpaw",
        "target_approval": None,
    }
    stale = {**current, "source_approval": "ask", "chat_mode": "workspace-ask"}
    reset = {"approval_preset": None}
    for unconfirmed in (None, stale):
        with pytest.raises(HTTPException) as blocked:
            await chat.save(
                "qwenpaw",
                settings=reset,
                expected_switch=unconfirmed,
            )
        assert blocked.value.status_code == 409
        assert blocked.value.detail["code"] == "harness_switch_changed"
        assert await chat.view() == view
    view = await chat.save("qwenpaw", settings=reset, expected_switch=current)
    assert view["effective_harness"] == "qwenpaw"
    assert not view["approval_mode"] and not view["settings"]
    # Without a choice of its own, the chat inherits the agent's level.
    await chat.admit("inherited")
    await chat.choose("qwenpaw", approval_preset="STRICT")
    with pytest.raises(HTTPException) as blocked:
        await chat.admit("inherited")
    assert blocked.value.status_code == 409


async def test_dispatch_uses_tighter_current_permissions_even_with_controls(
    chat,
):
    context = {
        "expected_session_backend": "codex",
        "expected_approval": "ask",
        "backend_controls": "full-access",
    }
    result = await chat.admit("ask", expected="codex")
    assert result["effective_approval"] == "read-only"

    async def stream(backend, request, settings, **kwargs):
        yield settings

    chat.workspace.backend_runtime.stream = stream
    assert await chat.dispatch(**context) == [
        {
            "sandbox": "read-only",
            "approval_policy": "on-request",
            "approvals_reviewer": "user",
        },
    ]
    await chat.choose("codex", approval_preset="full-access")
    with pytest.raises(ValueError, match="permissions changed"):
        await chat.dispatch(**context)


@pytest.fixture
def post(chat, monkeypatch):
    """Send one message through the console route, with the channel stubbed."""

    async def send(approval, stream):
        channel = SimpleNamespace(
            resolve_session_id=lambda **kwargs: CHAT["session_id"],
            stream_one=stream,
        )
        chat.workspace._service_manager.services.update(
            channel_manager=SimpleNamespace(
                get_channel=AsyncMock(return_value=channel),
            ),
        )
        monkeypatch.setattr(
            console,
            "get_agent_for_request",
            AsyncMock(return_value=chat.workspace),
        )
        content = [{"type": "text", "text": "check"}]
        payload = {
            **CHAT,
            "input": [{"role": "user", "content": content}],
            "request_context": {
                "expected_session_backend": "codex",
                "expected_approval": approval,
            },
        }
        request = SimpleNamespace(headers={})
        return await console.post_console_chat(payload, request)

    return send


@pytest.mark.parametrize("during_admission", [False, True])
async def test_broader_permissions_block_post_before_dispatch(
    chat,
    post,
    monkeypatch,
    during_admission,
):
    async def widen(*args, **kwargs):
        await chat.choose("codex", approval_preset="ask")

    if during_admission:
        runtime = chat.workspace.backend_runtime
        monkeypatch.setattr(runtime, "resume_binding", widen)
    else:
        await widen()

    # Either the page is stale, or the permission was tightened at admission
    # and widened again just before the tracker registers this run.
    stream = AsyncMock()
    with pytest.raises(HTTPException) as blocked:
        await post("ask" if during_admission else "read-only", stream)
    assert blocked.value.status_code == 409
    assert blocked.value.detail["code"] == "harness_approval_changed"
    assert blocked.value.detail["effective_approval"] == "ask"
    stream.assert_not_called()


async def test_console_preflights_once_and_rechecks_local_binding_at_send(
    chat,
    post,
    monkeypatch,
):
    checks = []

    async def resume(harness, identity, *, verify_live, **kwargs):
        checks.append((harness, verify_live))

    async def stream(payload):
        yield "data: done\n\n"

    runtime = chat.workspace.backend_runtime
    monkeypatch.setattr(runtime, "resume_binding", resume)
    admission = await get_harness_admission(
        chat.id,
        "codex",
        "read-only",
        chat.workspace,
    )
    assert not admission["issue"]
    response = await post("read-only", stream)
    sent = [item async for item in response.body_iterator]
    assert sent == ["data: done\n\n"]
    assert checks == [("codex", True), ("codex", False)]
