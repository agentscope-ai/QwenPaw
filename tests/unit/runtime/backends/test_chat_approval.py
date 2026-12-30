# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Check the same permission choice at selection, submission and dispatch."""

from asyncio import Event, Queue, create_task, current_task, timeout, wait
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.chats import api as chats_api
from qwenpaw.app.chats.api import (
    HarnessSwitchPreview,
    get_chat_harness,
    get_harness_admission,
    preview_chat_harness,
    set_chat_harness,
)
from qwenpaw.app.chats.harness_settings import (
    SessionBackendUpdate,
    check_harness_admission,
    save_first_choice,
)
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.chats.session import DatabaseSession
from qwenpaw.app.routers import console
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.plugins.activity import PluginBusyError
from qwenpaw.plugins.errors import SDKError, StaleContextError
from qwenpaw.plugins.harnesses import (
    HarnessApprovalPreset,
    HarnessCapabilities,
    HarnessMCPServerDefinition,
    HarnessModel,
    HarnessRuntimeCapabilities,
    HarnessSpec,
    HarnessStatus,
)
from qwenpaw.runtime.backends.approval import (
    resolve_approval,
    shown_by_older_client,
)
from qwenpaw.runtime.backends.execution import BackendExecution
from qwenpaw.schemas import AgentRequest
from tests.unit.app.harness_chat import CHAT, HarnessChat, choose_harness


@pytest.fixture
def specs():
    root = Path(__file__).resolve().parents[4] / "plugins" / "harness"
    registered = {}
    api = SimpleNamespace(
        register_harness=lambda spec: registered.update({spec.id: spec}),
    )
    for name in ("codex", "qoder", "claude-agent"):
        run_path(str(root / name / "main.py"))["Plugin"]().register(api)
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
    registered["unrestricted"] = HarnessSpec(
        id="unrestricted",
        label="Unrestricted",
        create=lambda *_: None,
        capabilities=HarnessCapabilities(
            session_handoff=True,
            verified_resume=True,
            approval_presets=(
                HarnessApprovalPreset("all", "All", mode="full-access"),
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
    assert resolve().settings == presets[-1].settings
    # The default supplies the policy this Agent setting leaves out.
    settings["sandbox"] = "read-only"
    assert resolve().key == "read-only"
    removed = {"harness_settings": {"codex": {"approval_preset": "retired"}}}
    prior = resolve_approval(profile, "codex", presets, removed)
    assert prior.key == "unavailable"
    settings["approval_policy"] = "never"
    custom = resolve().key
    assert custom.startswith("custom:")
    settings["model"] = "new"
    assert resolve().accepts(custom, presets)
    settings["approval_policy"] = "on-failure"
    assert not resolve().accepts(custom, presets)


@pytest.mark.parametrize(
    "runtime, settings, key",
    [
        ({"approval_preset": "retired"}, {}, "unavailable"),
        ({}, {}, "inherited"),
        ({}, {"policy": "other"}, "custom:"),
    ],
)
def test_a_preset_cannot_take_the_name_of_a_permission_that_is_none(
    runtime,
    settings,
    key,
):
    """Its chats could not tell the two apart, and refuse to send as the first."""
    preset = HarnessApprovalPreset("ask", "Ask", settings={"policy": "ask"})
    profile = SimpleNamespace(
        backend="qwenpaw",
        other_backend_settings={"plugin": settings},
    )
    saved = {"harness_settings": {"plugin": runtime}}
    none = resolve_approval(profile, "plugin", (preset,), saved)
    assert none.preset is None and none.key.startswith(key)

    named = {"approval_presets": (replace(preset, id=none.key),)}
    with pytest.raises(SDKError, match=f"'{none.key}' is reserved"):
        HarnessCapabilities(
            session_handoff=True,
            verified_resume=True,
            **named,
        )
    # A plugin from before chats saved a permission still loads.
    assert HarnessCapabilities(**named).approval_presets


@pytest.mark.parametrize(
    "harness, settings, projected",
    [
        ("codex", {"sandbox": "read-only"}, False),
        ("codex", {}, False),
        # The default preset, which a chat without a choice resolves to.
        (
            "codex",
            {"sandbox": "workspace-write", "approval_policy": "on-request"},
            True,
        ),
        # A sandbox saved without a policy means "ask" or "workspace". Both
        # can write.
        ("codex", {"sandbox": "workspace-write"}, True),
        # No preset has this policy.
        (
            "codex",
            {"sandbox": "workspace-write", "approval_policy": "on-failure"},
            False,
        ),
        # A read-only preset that a writable one extends is still read-only.
        ("layered", {"policy": "manual"}, False),
        ("layered", {"policy": "manual", "sandbox": "write"}, True),
        # Presets that say nothing of what they allow.
        ("undeclared", {"policy": "manual"}, False),
        ("undeclared", {}, False),
        ("unknown mode", {"policy": "manual"}, False),
        # From before presets had a mode, and it joins no chat of another.
        ("qoder", {"permission_mode": "plan"}, True),
        # It offers no choice, so there is nothing that it could restrict.
        ("no presets", {}, True),
    ],
)
@pytest.mark.parametrize("own", [True, False])
async def test_external_tools_reach_only_a_writable_permission(
    specs,
    tmp_path,
    harness,
    settings,
    projected,
    own,
):
    """In a chat that a user opened in the Console.

    Any other session gets its tools as it always did.
    """
    read = {"policy": "manual"}
    layered = HarnessCapabilities(
        approval_presets=(
            HarnessApprovalPreset(
                "ro",
                "Read",
                settings=read,
                mode="read-only",
            ),
            HarnessApprovalPreset(
                "rw",
                "Write",
                settings={**read, "sandbox": "write"},
                mode="workspace-ask",
            ),
        ),
    )
    joins = {"session_handoff": True, "verified_resume": True}
    undeclared = HarnessApprovalPreset("manual", "Manual", settings=read)
    capabilities = {
        **{name: specs[name].capabilities for name in ("codex", "qoder")},
        "layered": layered,
        "undeclared": HarnessCapabilities(
            **joins,
            approval_presets=(undeclared,),
        ),
        "unknown mode": HarnessCapabilities(
            **joins,
            approval_presets=(replace(undeclared, mode="read_only"),),
        ),
        "no presets": HarnessCapabilities(**joins),
    }[harness]

    @asynccontextmanager
    async def scope(**_):
        yield SimpleNamespace(resources=None, deadline=None, cancelled=False)

    entry = SimpleNamespace(
        assert_active=lambda: None,
        device_settings=lambda: {},
        spec=SimpleNamespace(capabilities=capabilities),
        _context=SimpleNamespace(_invocation=scope),
    )
    server = HarnessMCPServerDefinition("tool", "Tool", "stdio", "never-run")
    resolved = HarnessRuntimeCapabilities(mcp_servers=(server,))
    runtime = BackendExecution(tmp_path, registry=SimpleNamespace())
    runtime._resolver = SimpleNamespace(
        resolve=AsyncMock(return_value=resolved),
    )
    runtime._instance = AsyncMock(
        return_value=SimpleNamespace(tasks={}, backend=None),
    )
    runtime.own_chat = AsyncMock(return_value=own)
    call = runtime._invocation(entry, settings, running=True, **CHAT)
    async with call as (_, context):
        reached = bool(context.runtime_capabilities.mcp_servers)
        assert reached is (projected or not own)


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

    async def dispatch(self, host=False, **context):
        """Send a turn. The ``host`` sets the level of one nobody watches."""
        request = AgentRequest(**CHAT, input=[], request_context=context)
        request._host_approval = host
        return [s async for s in self.workspace._stream_query(request)]


@pytest.fixture
async def chat(tmp_path, monkeypatch, specs):
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    saved = await manager.create_chat(ChatSpec(**CHAT, name="test"))
    workspace = Workspace("test", str(tmp_path))
    workspace._service_manager.services.update(chat_manager=manager)
    workspace._config = SimpleNamespace(
        backend="codex",
        backend_settings={
            "sandbox": "workspace-write",
            "approval_policy": "on-request",
        },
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


async def test_a_chat_without_a_choice_runs_as_the_default_preset(chat, specs):
    chat.workspace.config.backend_settings.clear()
    assert (await chat.view())["effective_approval"] == "ask"

    async def stream(backend, request, settings, **kwargs):
        yield settings

    chat.workspace.backend_runtime.stream = stream
    ask = specs["codex"].capabilities.approval_presets[0]
    assert ask.is_default and await chat.dispatch() == [ask.settings]


async def test_a_permission_chosen_during_a_reply_is_the_next_turns(
    chat,
    specs,
):
    """A switch of the Harness still waits, and so does what no user chose."""
    choice = {
        "preferences_only": True,
        "settings": {"approval_preset": "read-only"},
    }
    switch = (await chat.preview("qwenpaw"))["expected_switch"]
    used = []

    async def stream(backend, request, settings, **kwargs):
        if not used:
            for target, update in (
                ("qwenpaw", {"expected_switch": switch}),
                ("codex", {**choice, "migrate_approval": True}),
            ):
                with pytest.raises(HTTPException) as busy:
                    await chat.save(target, **update)
                assert busy.value.status_code == 409
            await chat.save("codex", **choice)
        used.append(settings)
        yield settings

    chat.workspace.backend_runtime.stream = stream
    for _ in range(2):
        request = AgentRequest(**CHAT, input=[], request_context={})
        async for _ in chat.workspace._stream_as_writer(request):
            pass
    ask, *_ = presets = specs["codex"].capabilities.approval_presets
    read_only = next(p for p in presets if p.id == "read-only")
    assert used == [ask.settings, read_only.settings]
    async with chat.workspace.sessions.stop_session_writers(
        [tuple(CHAT.values())],
    ):
        with pytest.raises(HTTPException):
            await chat.save("codex", **choice)


async def test_a_message_sent_during_a_reply_waits_without_a_question(
    chat,
    tmp_path,
):
    """Where the reply leaves the thread is known, and checked, at its end."""
    workspace, history = chat.workspace, HarnessChat(tmp_path)
    workspace._service_manager.services.update(
        transcript_store=history.catalog,
    )
    workspace._backend_runtime = runtime = BackendExecution(
        tmp_path,
        workspace=workspace,
        registry=workspace.backend_runtime._registry,
    )
    during = []

    async def stream(*_, **__):
        history.begin("one", "codex", "Q", dispatch={})
        place = {"namespace": "account", "cwd": str(tmp_path)}
        history.bind("one", "codex", "native-1", **place)
        during.append(await chat.admit("ask"))
        yield

    runtime.stream = stream
    with closing(history.catalog):
        request = AgentRequest(**CHAT, input=[], request_context={})
        async for _ in workspace._stream_as_writer(request):
            pass
        assert [admission["issue"] for admission in during] == [None]
        # Codex never said how this turn ended.
        history.end("one", "cancelled")
        issue = (await chat.admit("ask"))["issue"]
        assert issue["action"] == "replace_incomplete_thread"


@pytest.mark.parametrize(
    "preset, adopted",
    [
        ("ask", True),
        ("read-only", True),
        # Not narrower than "ask": it has no way to ask for more.
        ("workspace", False),
        ("full-access", False),
    ],
)
async def test_old_browser_permission_can_only_restrict_a_chat(
    chat,
    preset,
    adopted,
):
    async def migrate(value):
        return await chat.save(
            "codex",
            preferences_only=True,
            settings={"approval_preset": value},
            migrate_approval=True,
        )

    before = await chat.view()
    with pytest.raises(HTTPException) as removed:
        await migrate("retired")
    assert removed.value.status_code == 422
    assert await chat.view() == before
    after = await migrate(preset)
    assert after["backend_id"] is None
    saved = after["settings"].get("codex", {}).get("approval_preset")
    assert saved == (preset if adopted else None)
    assert await migrate("full-access") == after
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
    "source,preset,target,result",
    [
        ("codex", "full-access", "reviewer", "ask"),
        ("codex", "read-only", "claude-agent", "ask"),
        ("claude-agent", "acceptEdits", "codex", "ask"),
        ("codex", "ask", "qwenpaw", None),
        ("reviewer", "read-only", "codex", "ask"),
        ("qwenpaw", "STRICT", "codex", "ask"),
        ("qwenpaw", "SMART", "codex", "ask"),
        ("qwenpaw", "OFF", "codex", "ask"),
    ],
)
async def test_first_switch_uses_the_targets_own_defaults(
    chat,
    source,
    preset,
    target,
    result,
):
    await chat.choose(source)
    view = await chat.choose(source, approval_preset=preset)
    launch = chat.workspace.backend_runtime.call = AsyncMock()
    plan = await chat.preview(
        target,
        chat_id=None,
        source=source,
        draft_presets={source: preset},
    )
    # A persisted chat ignores another tab's stale local settings.
    assert (
        await chat.preview(target, draft_presets={target: "full-access"})
        == plan
    )
    assert await chat.view() == view
    assert plan["expected_switch"]["target_approval"] == result
    switched = await chat.save(target, expected_switch=plan["expected_switch"])
    assert switched["effective_approval"] == result
    assert switched["settings"] == view["settings"]
    assert (await chat.choose(source))["effective_approval"] == preset
    launch.assert_not_awaited()


async def test_chat_permissions_round_trip_and_reset_independently(
    chat,
    monkeypatch,
):
    choices = {
        "codex": "full-access",
        "reviewer": "read-only",
        "qwenpaw": "STRICT",
    }
    for target, value in choices.items():
        await chat.choose(target)
        await chat.choose(target, approval_preset=value)
    for target, value in choices.items():
        assert (await chat.choose(target))["effective_approval"] == value

    async def run(self, request):
        yield request.request_context["approval_level"]

    monkeypatch.setattr("qwenpaw.app.workspace.workspace.Runtime.run", run)
    context = {"expected_approval": "STRICT", "approval_level": "OFF"}
    assert await chat.dispatch(**context) == ["STRICT"]
    # A scheduled job or a notification keeps the level the host set.
    assert await chat.dispatch(host=True, approval_level="OFF") == ["OFF"]
    # A decision review is kept: QwenPaw runs this chat of a Codex Agent.
    reviewer = SimpleNamespace(validate_model_selection=lambda *_: None)
    monkeypatch.setattr(
        "qwenpaw.services.session_thinking.resolve_decision_model",
        lambda _: (reviewer, "model"),
    )
    chat.workspace.config.decision_model = None
    await chat.choose("qwenpaw", approval_preset="JEV")
    assert await chat.dispatch(expected_approval="JEV") == ["JEV"]
    await chat.choose("qwenpaw", approval_preset="STRICT")
    await chat.choose("qwenpaw", approval_preset="OFF")
    with pytest.raises(ValueError, match="permissions changed"):
        await chat.dispatch(**context)
    view = await chat.choose("qwenpaw", approval_preset=None)
    assert view["effective_approval"] is None
    assert view["settings"] == {
        "codex": {"approval_preset": "full-access"},
        "reviewer": {"approval_preset": "read-only"},
    }
    await chat.admit("inherited")
    await chat.choose("qwenpaw", approval_preset="STRICT")
    with pytest.raises(HTTPException) as blocked:
        await chat.admit("inherited")
    assert blocked.value.status_code == 409


@pytest.mark.parametrize("declared", ["read-only", None])
async def test_native_mode_keeps_chat_permission_on_round_trip(
    chat,
    specs,
    declared,
):
    instance = "acp-" + "a" * 32
    peer = {"name": "Local", "id": instance, "command": "peer", "args": []}
    root = Path(__file__).resolve().parents[4] / "plugins" / "harness"
    register = run_path(str(root / "acp_agent" / "main.py"))["instances"]
    [specs[instance]] = register([peer])
    mode = HarnessApprovalPreset("native", "Plan", mode=declared)
    chat.workspace.backend_runtime.call = AsyncMock(
        return_value=HarnessStatus(session_modes=(mode,)),
    )

    await chat.choose("codex", approval_preset="read-only")
    preview = await chat.preview(instance)
    chat.workspace.backend_runtime.call.assert_not_awaited()
    plan = await chat.preview(instance, discover_modes=True)
    assert plan["expected_switch"] == preview["expected_switch"]
    assert plan["session_modes"][0]["id"] == mode.id
    with pytest.raises(HTTPException):
        await chat.choose(instance)
    selected = {"id": mode.id, "name": mode.name, "mode": declared}
    view = await chat.choose(instance, session_mode=selected)
    assert view["effective_approval"] == mode.id
    assert view["settings"]["codex"]["approval_preset"] == "read-only"
    assert (await chat.choose("codex"))["effective_approval"] == "read-only"
    view = await chat.choose("codex", approval_preset="ask")
    assert view["settings"][instance]["session_mode"] == selected
    assert (await chat.choose(instance))["effective_approval"] == mode.id


async def test_switch_requires_the_previewed_chat_permissions(chat):
    view = await chat.choose("codex", approval_preset="ask")
    current = (await chat.preview("qwenpaw"))["expected_switch"]
    assert current == {
        "source": "codex",
        "source_approval": "ask",
        "target": "qwenpaw",
        "target_approval": None,
    }
    for settings, expected in (
        (None, None),
        (None, {**current, "source_approval": "full-access"}),
        (None, {**current, "target_approval": "STRICT"}),
        ({"approval_preset": None}, current),
        ({"approval_preset": "OFF"}, current),
    ):
        with pytest.raises(HTTPException) as blocked:
            await chat.save(
                "qwenpaw",
                settings=settings,
                expected_switch=expected,
            )
        assert blocked.value.status_code == 409
        assert blocked.value.detail["code"] == "harness_switch_changed"
        assert await chat.view() == view


async def test_a_preview_is_checked_before_the_preferences_it_comes_with(
    chat,
    monkeypatch,
):
    """Also where only preferences are saved. It never grants a permission."""
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config_async",
        AsyncMock(return_value=chat.workspace.config),
    )
    chat.workspace.backend_runtime.call = AsyncMock(
        return_value=[HarnessModel("small", "Small")],
    )
    current = (await chat.preview("codex"))["expected_switch"]
    stale = {**current, "source_approval": "full-access"}
    before = await chat.view()
    for settings, expected, status in (
        ({"model": None}, stale, 409),
        ({"model": "gone"}, stale, 409),
        ({"model": "gone"}, current, 422),
        ({"approval_preset": "read-only"}, current, 409),
        ({"model": "small", "approval_preset": None}, current, 409),
        ({"model": "small"}, current, None),
    ):
        save = chat.save(
            "codex",
            preferences_only=True,
            settings=settings,
            expected_switch=expected,
        )
        if status is None:
            view = await save
            assert view["settings"] == {"codex": {"model": "small"}}
            continue
        with pytest.raises(HTTPException) as blocked:
            await save
        assert blocked.value.status_code == status
        assert await chat.view() == before
    # A permission that cannot be adopted keeps the chat, whatever the
    # preview that comes with it.
    kept = await chat.choose("codex", approval_preset="ask")
    migrated = await chat.save(
        "codex",
        preferences_only=True,
        migrate_approval=True,
        settings={"approval_preset": "read-only"},
        expected_switch=stale,
    )
    assert migrated == kept


@pytest.fixture
def first_message(chat, monkeypatch):
    """Save what a draft sends with the first message of its chat."""
    monkeypatch.setattr(
        "qwenpaw.app.chats.harness_settings._chat_has_started",
        AsyncMock(return_value=False),
    )

    async def save(**choice):
        return await save_first_choice(
            chat.workspace,
            await chat.workspace.chat_manager.get_chat(chat.id),
            SessionBackendUpdate(**choice),
        )

    return save


async def test_first_message_persists_all_draft_choices(chat, first_message):
    await first_message(
        backend_id="codex",
        settings={"approval_preset": "full-access"},
        draft_settings={"qwenpaw": {"approval_preset": "STRICT"}},
    )
    assert (await chat.view())["effective_approval"] == "full-access"
    assert (await chat.choose("qwenpaw"))["effective_approval"] == "STRICT"


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize(
    "harness, models, refusal, kept",
    [
        # Uninstalled or disabled: it can take none of its preferences.
        ("removed", None, 409, {}),
        # It offers no choice of model. The permission is still valid.
        (
            "reviewer",
            None,
            422,
            {"reviewer": {"approval_preset": "read-only"}},
        ),
        # Its models cannot be read.
        (
            "codex",
            SDKError("Codex is not installed"),
            409,
            {"codex": {"approval_preset": "read-only"}},
        ),
        # Its list no longer has the model, which goes with its effort.
        (
            "codex",
            [HarnessModel("other", "Other")],
            422,
            {"codex": {"approval_preset": "read-only"}},
        ),
        # The model is listed and no longer takes the effort.
        (
            "codex",
            [HarnessModel("small", "Small", reasoning_efforts=("high",))],
            422,
            {"codex": {"model": "small", "approval_preset": "read-only"}},
        ),
        # It offers neither a model nor this permission, which is kept.
        (
            "unrestricted",
            None,
            422,
            {"unrestricted": {"approval_preset": "read-only"}},
        ),
        # It is uninstalled while its models are read.
        ("codex", StaleContextError("uninstalled"), 409, {}),
        # Its process ends, or its plugin is busy, while they are read.
        (
            "codex",
            BrokenPipeError(),
            BrokenPipeError,
            {"codex": {"approval_preset": "read-only"}},
        ),
        (
            "codex",
            PluginBusyError("codex", 1),
            PluginBusyError,
            {"codex": {"approval_preset": "read-only"}},
        ),
    ],
)
async def test_a_stale_preference_refuses_only_the_harness_it_selects(
    chat,
    first_message,
    monkeypatch,
    selected,
    harness,
    models,
    refusal,
    kept,
):
    """What a draft remembered for another Harness refuses nothing."""
    runtime = chat.workspace.backend_runtime
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config_async",
        AsyncMock(return_value=chat.workspace.config),
    )
    if harness == "removed":
        runtime._registry.require = Mock(
            side_effect=SDKError("backend_unavailable"),
        )

    async def read_models(*_):
        if isinstance(models, StaleContextError):
            runtime._registry.require = Mock(side_effect=models)
        if isinstance(models, Exception):
            raise models
        return models

    runtime.call = read_models
    draft = {
        "model": "small",
        "reasoning_effort": "low",
        "approval_preset": "read-only",
    }
    choice = (
        {"backend_id": harness, "settings": draft}
        if selected
        else {"backend_id": "qwenpaw", "draft_settings": {harness: draft}}
    )
    before = await chat.view()
    if selected:
        # An error that is no refusal reaches the caller as it is.
        error = HTTPException if isinstance(refusal, int) else refusal
        with pytest.raises(error) as refused:
            await first_message(**choice)
        if error is HTTPException:
            assert refused.value.status_code == refusal
        assert await chat.view() == before
        return
    await first_message(**choice)
    view = await chat.view()
    assert view["backend_id"] == "qwenpaw" and view["settings"] == kept
    if harness == "unrestricted":
        # Sending there waits until the user chooses one that it offers.
        switched = await chat.choose(harness)
        assert switched["effective_approval"] == "unavailable"


@pytest.mark.parametrize("when", ["before", "during", "after"])
@pytest.mark.parametrize("selected", [True, False])
async def test_a_harness_removed_at_any_point_of_a_save_is_a_conflict(
    chat,
    first_message,
    monkeypatch,
    when,
    selected,
):
    """Its permissions are read again once its models are known.

    What a draft remembered for it is dropped, and the draft is saved.
    """
    runtime = chat.workspace.backend_runtime
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config_async",
        AsyncMock(return_value=chat.workspace.config),
    )
    removed = Mock(side_effect=StaleContextError("uninstalled"))

    async def read_models(*_):
        runtime._registry.require = removed
        if when == "during":
            raise StaleContextError("uninstalled")
        return [HarnessModel("small", "Small")]

    runtime.call = read_models
    if when == "before":
        runtime._registry.require = removed
    draft = {"model": "small", "approval_preset": "read-only"}
    if not selected:
        await first_message(
            backend_id="qwenpaw",
            draft_settings={"codex": draft},
        )
        view = await chat.view()
        assert view["backend_id"] == "qwenpaw" and view["settings"] == {}
        return
    before = await chat.workspace.chat_manager.get_chat(chat.id)
    app = FastAPI()
    app.include_router(chats_api.router)
    app.dependency_overrides[chats_api.get_workspace] = lambda: chat.workspace
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.put(
            f"/chats/{chat.id}/harness",
            json={
                "backend_id": "codex",
                "settings": draft,
                "preferences_only": True,
            },
        )
    assert response.status_code == 409
    assert "uninstalled" in response.json()["detail"]
    assert await chat.workspace.chat_manager.get_chat(chat.id) == before


@pytest.mark.parametrize(
    "ending, sent, started",
    [
        ("completed", False, True),
        ("failed", True, True),
        ("cancelled", True, True),
        # A turn that failed before it was sent reached no Harness.
        ("failed", False, False),
    ],
)
async def test_a_chat_without_history_can_choose_any_installed_harness(
    chat,
    specs,
    tmp_path,
    ending,
    sent,
    started,
):
    """A Harness without handoff cannot join a chat that has other turns."""
    specs["solo"] = HarnessSpec(
        id="solo",
        label="Solo",
        create=lambda *_: None,
        capabilities=HarnessCapabilities(fork_mode="turn"),
    )
    history = HarnessChat(tmp_path)
    chat.workspace._service_manager.services.update(
        session=SimpleNamespace(ensure_legacy_migrated=AsyncMock()),
        transcript_store=history.catalog,
    )
    with closing(history.catalog):
        await chat.choose("qwenpaw")
        chosen = await chat.choose("solo")
        assert chosen["effective_harness"] == "solo"
        await chat.choose("qwenpaw")
        dispatch = {} if sent else None
        history.begin("one", "qwenpaw", "Q", "A", dispatch=dispatch)
        history.end("one", ending)
        if not started:
            assert (await chat.choose("solo"))["effective_harness"] == "solo"
            return
        with pytest.raises(HTTPException) as blocked:
            await chat.choose("solo")
        assert blocked.value.status_code == 409
        assert "switching within a chat" in blocked.value.detail


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize("target", ["codex", "qwenpaw"])
@pytest.mark.parametrize(
    "ending, during_save, harness",
    [
        ("failed", False, "codex"),
        ("cancelled", False, "codex"),
        ("completed", True, "codex"),
        # Another request chose the Harness after this one read the chat.
        ("completed", False, "qwenpaw"),
    ],
)
async def test_a_first_choice_after_the_first_turn_changes_nothing(
    chat,
    tmp_path,
    monkeypatch,
    ending,
    during_save,
    harness,
    target,
    queued,
):
    """The turn may also end while the request reads the model catalog.

    A message that waited in a queue is not refused for its draft: it runs
    as the chat that started meanwhile is set.
    """
    workspace, history = chat.workspace, HarnessChat(tmp_path)
    manager = workspace.chat_manager
    workspace._service_manager.services.update(
        session=SimpleNamespace(ensure_legacy_migrated=AsyncMock()),
        transcript_store=history.catalog,
    )
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config_async",
        AsyncMock(return_value=workspace.config),
    )

    def first_turn():
        history.begin("one", harness, "Q", "A", dispatch={})
        history.end("one", ending)

    async def models(*_):
        if during_save:
            first_turn()
        return [HarnessModel("small", "Small")]

    workspace.backend_runtime.call = models
    draft = {"model": "small", "approval_preset": "full-access"}
    choice = (
        {"settings": draft}
        if target == "codex"
        else {"draft_settings": {"codex": draft}}
    )
    with closing(history.catalog):
        before = await manager.get_chat(chat.id)
        if harness != "codex":
            await choose_harness(manager, chat.id, harness)
        current = await manager.get_chat(chat.id)
        if not during_save:
            first_turn()
        save = save_first_choice(
            workspace,
            before,
            SessionBackendUpdate(backend_id=target, **choice),
            queued=queued,
        )
        if target == harness or queued:
            # The chat's own Harness is no error. Its draft is still dropped.
            assert await save == current
        else:
            with pytest.raises(HTTPException) as blocked:
                await save
            assert blocked.value.status_code == 409
            assert "already has history" in blocked.value.detail
        assert await manager.get_chat(chat.id) == current


@pytest.mark.parametrize("meta", [None, {"pawapp": {"app_id": "notes"}}])
async def test_a_late_first_choice_is_not_for_a_chat_that_is_no_longer_there(
    chat,
    monkeypatch,
    meta,
):
    """It was deleted, or went to an app, while the request waited."""
    manager = chat.workspace.chat_manager
    before = await manager.get_chat(chat.id)
    now = meta and before.model_copy(update={"meta": meta})
    monkeypatch.setattr(
        "qwenpaw.app.chats.harness_settings._chat_has_started",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(manager, "get_chat", AsyncMock(return_value=now))
    with pytest.raises(HTTPException) as missing:
        await save_first_choice(
            chat.workspace,
            before,
            SessionBackendUpdate(backend_id="codex"),
        )
    assert missing.value.status_code == 404


@pytest.mark.parametrize(
    "ending, dispatch, saved, accepted",
    [
        # Allocated by the first request, which has yet to save the choice.
        (None, None, None, True),
        ("completed", None, None, False),
        # A command that opened no thread, and a turn that failed once sent.
        ("completed", {"managed_command": True}, None, False),
        ("failed", {}, None, False),
        # A turn that failed before it was sent reached no Harness.
        ("failed", None, None, True),
        # Reset to the Agent's default, and preferences saved on their own.
        (None, None, {"backend": None}, False),
        (
            None,
            None,
            {
                "backend": "codex",
                "preferences": {"model": "small"},
                "preferences_only": True,
            },
            False,
        ),
    ],
)
async def test_the_browser_is_told_whether_its_first_choice_still_applies(
    chat,
    tmp_path,
    ending,
    dispatch,
    saved,
    accepted,
):
    workspace, history = chat.workspace, HarnessChat(tmp_path)
    workspace._service_manager.services.update(
        session=SimpleNamespace(ensure_legacy_migrated=AsyncMock()),
        transcript_store=history.catalog,
    )
    with closing(history.catalog):
        if ending:
            history.begin("one", "codex", "Q", "A", dispatch=dispatch)
            history.end("one", ending)
        if saved:
            await choose_harness(
                workspace.chat_manager,
                chat.id,
                **saved,
            )
        view = await get_chat_harness(chat.id, workspace, draft=True)
        assert view.pop("accepts_draft") is accepted
        # Without a draft, the browser asks for the selection alone.
        assert view == await chat.view()


async def test_removed_permission_blocks_sending_until_changed(chat):
    await choose_harness(
        chat.workspace.chat_manager,
        chat.id,
        "unrestricted",
        preferences={"approval_preset": "retired"},
    )
    view = await chat.view()
    assert view["effective_approval"] == "unavailable"
    with pytest.raises(HTTPException) as blocked:
        await chat.admit("unavailable")
    assert blocked.value.detail["code"] == "harness_approval_unavailable"
    with pytest.raises(ValueError, match="cannot apply"):
        await chat.dispatch(expected_approval="unavailable")
    # An older page is told first that the chat has another permission than
    # the one it shows.
    for controls, code in (("all", "changed"), ("retired", "unavailable")):
        with pytest.raises(HTTPException) as blocked:
            await chat.admit(None, legacy_controls=controls)
        assert blocked.value.detail["code"] == "harness_approval_" + code
    view = await chat.choose("unrestricted", approval_preset="all")
    assert view["effective_approval"] == "all"


@pytest.mark.parametrize(
    "levels, sent, after_agent_change",
    [
        # The Agent's "high" does not exist on this model.
        (("low",), None, None),
        # A compatible level is saved with the model, so later changes to
        # the Agent cannot send an unsupported one.
        (("low", "high"), "high", "high"),
    ],
)
async def test_chat_model_only_keeps_a_supported_agent_effort(
    chat,
    monkeypatch,
    levels,
    sent,
    after_agent_change,
):
    config = chat.workspace.config
    config.backend_settings = {"model": "large", "reasoning_effort": "high"}
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config_async",
        AsyncMock(return_value=config),
    )
    models = [
        HarnessModel("small", "Small", reasoning_efforts=levels),
        HarnessModel("large", "Large", reasoning_efforts=("low", "high")),
    ]
    catalog = chat.workspace.backend_runtime.call = AsyncMock(
        return_value=models,
    )

    async def stream(backend, request, settings, **kwargs):
        yield settings["model"], settings.get("reasoning_effort")

    chat.workspace.backend_runtime.stream = stream
    assert await chat.dispatch() == [("large", "high")]
    view = await chat.choose("codex", model="small")
    assert view["settings"]["codex"].get("reasoning_effort") == sent
    assert await chat.dispatch() == [("small", sent)]
    config.backend_settings["reasoning_effort"] = "ultra"
    assert await chat.dispatch() == [("small", after_agent_change)]
    # Clearing the level does not bring the Agent's one back.
    await chat.choose("codex", reasoning_effort=None)
    assert await chat.dispatch() == [("small", None)]
    # Following the Agent's model again also restores its level.
    await chat.choose("codex", model=None)
    assert await chat.dispatch() == [("large", "ultra")]
    # Only saving a model reads the catalog, never a send.
    catalog.assert_awaited_once()


@pytest.mark.parametrize(
    "first, second, expected",
    [
        # The effort saved first decides over the Agent's "high".
        (
            {"reasoning_effort": "low"},
            {"model": "small"},
            {"model": "small", "reasoning_effort": "low"},
        ),
        (
            {"model": "small"},
            {"reasoning_effort": "low"},
            {"model": "small", "reasoning_effort": "low"},
        ),
        # A cleared effort stays cleared. One that was not named is inherited.
        (
            {"model": "small"},
            {"reasoning_effort": None},
            {"model": "small"},
        ),
        (
            {"approval_preset": "read-only"},
            {"model": "small"},
            {
                "approval_preset": "read-only",
                "model": "small",
                "reasoning_effort": "high",
            },
        ),
        # Clearing the model clears its effort.
        ({"model": "small"}, {"model": None}, None),
        # Neither is wrong alone. The later one is refused.
        ({"model": "tiny"}, {"reasoning_effort": "high"}, {"model": "tiny"}),
        (
            {"reasoning_effort": "high"},
            {"model": "tiny"},
            {"reasoning_effort": "high"},
        ),
    ],
)
@pytest.mark.parametrize("overlap", [False, True])
async def test_two_choices_during_a_reply_end_as_if_made_in_turn(
    chat,
    monkeypatch,
    first,
    second,
    expected,
    overlap,
):
    workspace, manager = chat.workspace, chat.workspace.chat_manager
    config = workspace.config
    config.backend_settings = {"model": "large", "reasoning_effort": "high"}
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config_async",
        AsyncMock(return_value=config),
    )
    both = ("low", "high")
    workspace.backend_runtime.call = AsyncMock(
        return_value=[
            HarnessModel("large", "Large", reasoning_efforts=both),
            HarnessModel("small", "Small", reasoning_efforts=both),
            HarnessModel("tiny", "Tiny", reasoning_efforts=("low",)),
        ],
    )
    refused = "tiny" in (first.get("model"), second.get("model"))

    async def save(settings):
        return await chat.save(
            "codex",
            preferences_only=True,
            settings=settings,
        )

    async def save_both():
        if not overlap:
            await save(first)
            return await save(second)
        # Both have read the chat before either is written, and then they
        # are written in this order.
        write = manager.edit_runtime_context
        reached, released = Queue(), {}

        async def ordered(*args):
            released[current_task()] = go = Event()
            reached.put_nowait(current_task())
            await go.wait()
            return await write(*args)

        with monkeypatch.context() as patched:
            patched.setattr(manager, "edit_runtime_context", ordered)
            saves = [create_task(save(first)), create_task(save(second))]
            for _ in saves:
                await reached.get()
            for saving in saves:
                released[saving].set()
                await wait([saving])
        return [await saving for saving in saves]

    ran = []

    async def stream(backend, request, settings, **_):
        if not ran:
            if refused:
                with pytest.raises(HTTPException) as blocked:
                    await save_both()
                assert blocked.value.status_code == 422
            else:
                await save_both()
        ran.append((settings["model"], settings.get("reasoning_effort")))
        yield

    workspace.backend_runtime.stream = stream
    request = AgentRequest(**CHAT, input=[], request_context={})
    async with timeout(5):
        async for _ in workspace._stream_as_writer(request):
            pass
    # The reply keeps the settings that it started with.
    assert ran == [("large", "high")]
    assert (await chat.view())["settings"].get("codex") == expected


@pytest.mark.parametrize(
    "saving, meanwhile, outcome",
    [
        # A browser's own permission never replaces one that a tab saved.
        ("migrate", {"approval_preset": "ask"}, "kept"),
        ("migrate", {"model": "small"}, "saved"),
        # The switch was confirmed for another permission.
        ("switch", {"approval_preset": "read-only"}, "harness_switch_changed"),
        ("switch", {"model": "small"}, "saved"),
        ("switch", "harness", 409),
        ("prefer", "harness", 409),
        ("prefer", {"approval_preset": "read-only"}, "saved"),
        # The first draft gives way to whatever the chat saved.
        ("draft", "harness", "kept"),
        ("draft", {"approval_preset": "read-only"}, "kept"),
        # What is no Harness setting concerns none of them.
        *((saving, "project", "saved") for saving in ("migrate", "switch")),
        *((saving, "project", "saved") for saving in ("prefer", "draft")),
    ],
)
async def test_a_save_is_judged_by_what_its_chat_saved_last(
    chat,
    first_message,
    monkeypatch,
    saving,
    meanwhile,
    outcome,
):
    manager = chat.workspace.chat_manager
    restrict = {"approval_preset": "read-only"}
    saves = {
        "migrate": lambda: chat.save(
            "codex",
            preferences_only=True,
            settings=restrict,
            migrate_approval=True,
        ),
        "switch": lambda: chat.save("qwenpaw", **plan),
        "prefer": lambda: chat.save(
            "codex",
            preferences_only=True,
            settings={"approval_preset": "full-access"},
        ),
        "draft": lambda: first_message(backend_id="qwenpaw"),
    }
    plan = await chat.preview("qwenpaw")
    write, between = manager.edit_runtime_context, []

    async def late(*args):
        # Everything was read, and another request saves before this one.
        monkeypatch.setattr(manager, "edit_runtime_context", write)
        if meanwhile == "harness":
            await choose_harness(manager, chat.id, "reviewer")
        elif meanwhile == "project":
            await manager.set_session_project_dirs(chat.id, [{"path": "/p"}])
        else:
            await choose_harness(manager, chat.id, "codex", meanwhile, True)
        between.append(await manager.get_chat(chat.id))
        return await write(*args)

    monkeypatch.setattr(manager, "edit_runtime_context", late)
    if outcome in ("kept", "saved"):
        await saves[saving]()
    else:
        with pytest.raises(HTTPException) as blocked:
            await saves[saving]()
        assert blocked.value.status_code == 409
        if outcome != 409:
            assert blocked.value.detail["code"] == outcome
    after = (await manager.get_chat(chat.id)).meta["runtime_context"]
    before = between[0].meta["runtime_context"]
    if outcome != "saved":
        assert after == before
        return
    # Its own change is added to the ones that were saved meanwhile.
    assert after != before
    if meanwhile == "project":
        assert after["project_dirs"] == before["project_dirs"]
    elif "model" in meanwhile:
        assert after["harness_settings"]["codex"]["model"] == "small"


async def test_dispatch_uses_tighter_current_permissions_even_with_controls(
    chat,
):
    context = {
        "expected_session_backend": "codex",
        "expected_approval": "full-access",
        "backend_controls": "full-access",
    }
    result = await chat.admit("full-access", expected="codex")
    assert result["effective_approval"] == "ask"

    async def stream(backend, request, settings, **kwargs):
        yield settings

    chat.workspace.backend_runtime.stream = stream
    assert await chat.dispatch(**context) == [
        {"sandbox": "workspace-write", "approval_policy": "on-request"},
    ]
    await chat.choose("codex", approval_preset="full-access")
    with pytest.raises(ValueError, match="permissions changed"):
        await chat.dispatch(**{**context, "expected_approval": "ask"})
    # Only a turn the host runs keeps the controls it names in this chat.
    named = {"sandbox": "read-only"}
    full = {"sandbox": "danger-full-access", "approval_policy": "never"}
    assert await chat.dispatch(backend_controls=named) == [full]
    sent = await chat.dispatch(host=True, backend_controls=named)
    assert sent == [{**full, **named}]
    # A job with a model of the built-in agent expects that agent. It does
    # not run on the Harness that the chat has chosen by now, whatever its
    # request says of following the chat.
    reached = chat.workspace.backend_runtime.stream = Mock()
    job = {"expected_session_backend": "qwenpaw"}
    for named in (job, {**job, "follows_chat_selection": True}):
        with pytest.raises(ValueError, match="Harness changed"):
            await chat.dispatch(host=True, **named)
    reached.assert_not_called()


@pytest.mark.parametrize(
    "shown, accepted",
    [
        ("ask", True),
        # Not even with less: its user has yet to choose for this chat.
        ("full-access", False),
        ("read-only", False),
        ("retired", False),
    ],
)
async def test_an_older_page_sends_only_with_the_permission_it_shows(
    chat,
    specs,
    shown,
    accepted,
):
    presets = {p.id: p for p in specs["codex"].capabilities.approval_presets}
    # It sends the settings of its own choice with the message, and no
    # expectation. The chat runs with "ask".
    controls = presets[shown].settings if shown in presets else {"old": shown}
    assert shown_by_older_client(HarnessCapabilities(), controls) is None
    if accepted:
        admitted = await chat.admit(None, legacy_controls=controls)
        assert admitted["effective_approval"] == "ask"
        return
    with pytest.raises(HTTPException) as refused:
        await chat.admit(None, legacy_controls=controls)
    assert refused.value.detail["code"] == "harness_approval_changed"
    # After a switch, the page still shows the Harness it was opened with.
    await chat.choose("qwenpaw")
    with pytest.raises(HTTPException, match="Harness changed"):
        await chat.admit(None, legacy_controls=controls)


@pytest.mark.parametrize(
    "saved, shown, accepted",
    [
        # A chat that saved no permission runs with the level sent.
        (None, "STRICT", True),
        ("STRICT", "strict", True),
        # Not even with less: its user has yet to choose for this chat.
        ("OFF", "STRICT", False),
        ("STRICT", "OFF", False),
    ],
)
async def test_an_older_built_in_page_sends_only_with_the_level_it_shows(
    chat,
    saved,
    shown,
    accepted,
):
    await chat.choose("qwenpaw")
    if saved:
        await chat.choose("qwenpaw", approval_preset=saved)
    # It sends the level of its own choice with the message, and no
    # expectation.
    if accepted:
        admitted = await chat.admit(None, legacy_level=shown)
        assert admitted["effective_approval"] == saved
    else:
        with pytest.raises(HTTPException) as refused:
            await chat.admit(None, legacy_level=shown)
        assert refused.value.detail["code"] == "harness_approval_changed"
        assert refused.value.detail["effective_approval"] == saved
    # A page that says what it expects is checked against that alone.
    stated = dict(expected="qwenpaw", legacy_level=shown)
    await chat.admit(saved or "inherited", **stated)
    # After a switch, the page still shows the built-in agent.
    await chat.choose("codex")
    with pytest.raises(HTTPException, match="Harness changed"):
        await chat.admit(None, legacy_level=shown)


async def test_a_chat_of_another_channel_keeps_the_controls_it_had(
    chat,
    specs,
):
    workspace = chat.workspace
    elsewhere = {**CHAT, "channel": "dingtalk"}
    saved = await workspace.chat_manager.create_chat(
        ChatSpec(**elsewhere, name="elsewhere"),
    )
    other = SavedChat(workspace, saved.id)
    view = await other.view()
    assert view["effective_approval"] is None
    assert not view["session_controls"]
    assert (await chat.view())["session_controls"]
    presets = {p.id: p for p in specs["codex"].capabilities.approval_presets}
    tight = presets["read-only"].settings
    # What the page sends is the permission, not an expectation to check.
    admitted = await other.admit(None, legacy_controls=tight)
    assert admitted["effective_approval"] is None

    async def stream(backend, request, settings, **kwargs):
        yield settings

    async def run(**context):
        request = AgentRequest(**elsewhere, input=[], request_context=context)
        return [s async for s in workspace._stream_query(request)]

    workspace.backend_runtime.stream = stream
    workspace.config.backend_settings.clear()
    assert await run(backend_controls=tight) == [tight]
    # A run that names no permission is sent the Agent's settings alone, as
    # it always was: the Harness starts it with its own default.
    assert await run() == [{}]
    # So is one that names only a model.
    model = {"model": "x"}
    assert await run(backend_controls=model) == [model]
    # It may name part of one, over what the Agent sets.
    workspace.config.backend_settings["approval_policy"] = "never"
    part = {"sandbox": "read-only"}
    assert await run(backend_controls=part) == [
        {"approval_policy": "never", **part},
    ]


async def test_only_a_harness_with_handoff_runs_in_the_chat_project(
    chat,
    specs,
    tmp_path,
):
    """Any other Harness stays in the workspace, as it always did."""
    plain = HarnessCapabilities()
    specs["plain"] = HarnessSpec("plain", "Plain", lambda *_: None, plain)
    workspace = chat.workspace
    project = tmp_path / "project"
    project.mkdir()
    saved = await workspace.chat_manager.set_session_project_dirs(
        chat.id,
        [{"path": str(project)}],
    )

    def run_in(harness):
        return Workspace.harness_project(workspace, None, saved, harness)

    assert await run_in("codex") == project
    assert await run_in("plain") == workspace.workspace_dir
    project.rmdir()
    with pytest.raises(ValueError, match="Project directory unavailable"):
        await run_in("codex")
    assert await run_in("plain") == workspace.workspace_dir


@pytest.fixture
def post(chat, monkeypatch):
    """Send one message through the console route, with the channel stubbed."""

    async def send(approval, stream, context=None, queued=False):
        channel = ConsoleChannel(process=Mock(), enabled=True, bot_prefix="")
        channel.stream_one = stream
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
            # An older page sends its own permission, and no expectation.
            # A draft sends its choices.
            "request_context": context
            or {
                "expected_session_backend": "codex",
                "expected_approval": approval,
            },
        }
        request = SimpleNamespace(headers={})
        if queued:
            body = console.ConsoleChatInput(
                chat_id=chat.id,
                input=payload["input"],
                **payload["request_context"],
            )
            return await console.post_console_chat_input(body, request)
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
        await chat.choose("codex", approval_preset="full-access")

    if during_admission:
        runtime = chat.workspace.backend_runtime
        monkeypatch.setattr(runtime, "resume_binding", widen)
    else:
        await widen()

    # Either the page is stale, or the permission was tightened at admission
    # and widened again just before the tracker registers this run.
    stream = AsyncMock()
    with pytest.raises(HTTPException) as blocked:
        await post("full-access" if during_admission else "ask", stream)
    assert blocked.value.status_code == 409
    assert blocked.value.detail["code"] == "harness_approval_changed"
    assert blocked.value.detail["effective_approval"] == "full-access"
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
        "ask",
        chat.workspace,
    )
    assert not admission["issue"]
    response = await post("ask", stream)
    sent = [item async for item in response.body_iterator]
    assert sent == ["data: done\n\n"]
    assert checks == [("codex", True), ("codex", False)]


@pytest.mark.usefixtures("first_message")
@pytest.mark.parametrize(
    "harness, dirs, kept",
    [
        ("codex", ["missing"], None),
        ("codex", ["missing", "existing"], None),
        # One that is not the first is dropped, as it always was.
        ("codex", ["existing", "missing"], ["existing"]),
        # The built-in agent runs in what is left, as it always did.
        ("qwenpaw", ["missing", "existing"], ["existing"]),
    ],
)
async def test_a_harness_does_not_start_without_its_first_project(
    chat,
    post,
    tmp_path,
    harness,
    dirs,
    kept,
):
    """It would start its thread elsewhere, and resume only there."""
    (tmp_path / "existing").mkdir()
    manager = chat.workspace.chat_manager
    before = await manager.get_chat(chat.id)

    async def stream(payload):
        yield "data: done\n\n"

    draft = {
        "session_backend": {"backend_id": harness},
        "session_project_dirs": [str(tmp_path / name) for name in dirs],
    }
    if kept is None:
        with pytest.raises(HTTPException) as refused:
            await post(None, stream, draft)
        assert refused.value.status_code == 422
        assert refused.value.detail.endswith("missing")
        # Nothing of the draft is saved.
        assert await manager.get_chat(chat.id) == before
        return
    response = await post(None, stream, draft)
    assert [item async for item in response.body_iterator]
    saved = (await manager.get_chat(chat.id)).meta["runtime_context"]
    assert saved["backend"] == harness
    assert [Path(d["path"]).name for d in saved["project_dirs"]] == kept


@pytest.mark.usefixtures("first_message")
@pytest.mark.parametrize(
    "harness, meanwhile, kept",
    [
        ("codex", "gone", None),
        # Its name leads to another directory by now.
        ("codex", "moved", None),
        # The draft gave way to a chat that another request started.
        ("started", "gone", None),
        ("codex", "second gone", ["first"]),
        # A Harness without handoff runs in the workspace. It is given what
        # is left, as it always was.
        ("solo", "gone", ["second"]),
    ],
)
async def test_a_first_project_that_goes_meanwhile_is_not_replaced(
    chat,
    post,
    specs,
    tmp_path,
    monkeypatch,
    harness,
    meanwhile,
    kept,
):
    """It is there when the message is checked, and not when it is saved."""
    plain = HarnessCapabilities(model_selection=True)
    specs["solo"] = HarnessSpec("solo", "Solo", lambda *_: None, plain)
    workspace, manager = chat.workspace, chat.workspace.chat_manager
    first, second = tmp_path / "first", tmp_path / "second"
    second.mkdir()
    if meanwhile == "moved":
        (tmp_path / "home").mkdir()
        first.symlink_to(tmp_path / "home")
    else:
        first.mkdir()
    save = console.save_first_choice

    async def later(*args, **kwargs):
        # The directory changes while the models of the draft are read.
        if harness == "started":
            await choose_harness(manager, chat.id, "codex")
        if meanwhile == "moved":
            first.unlink()
            first.symlink_to(second)
        else:
            (second if meanwhile == "second gone" else first).rmdir()
        return await save(*args, **kwargs)

    monkeypatch.setattr(console, "save_first_choice", later)
    ran = []

    async def stream(payload):
        ran.append(payload)
        yield "data: done\n\n"

    draft = {
        "session_backend": {
            "backend_id": "qwenpaw" if harness == "started" else harness,
        },
        "session_project_dirs": [str(first), str(second)],
    }
    if kept is None:
        with pytest.raises(HTTPException) as refused:
            await post(None, stream, draft)
        assert refused.value.status_code == 422
        named = "home" if meanwhile == "moved" else "first"
        assert refused.value.detail.endswith(named)
    else:
        response = await post(None, stream, draft)
        assert [item async for item in response.body_iterator]
    assert bool(ran) is bool(kept)
    assert not workspace.sessions.active_run(chat.id)
    saved = (await manager.get_chat(chat.id)).meta["runtime_context"]
    # The Harness was saved before that, and stays.
    assert saved["backend"] == ("codex" if harness == "started" else harness)
    names = [Path(d["path"]).name for d in saved.get("project_dirs", ())]
    assert names == (kept or [])


@pytest.mark.parametrize("changed", [None, "Harness", "permission"])
async def test_an_older_built_in_page_is_checked_again_as_its_run_registers(
    chat,
    post,
    monkeypatch,
    changed,
):
    await chat.choose("qwenpaw")
    register = console.receive_channel

    async def meanwhile(*args, **kwargs):
        # Another tab changes the chat once the message was admitted.
        if changed == "Harness":
            await chat.choose("codex")
        elif changed:
            await chat.choose("qwenpaw", approval_preset="OFF")
        return await register(*args, **kwargs)

    monkeypatch.setattr(console, "receive_channel", meanwhile)
    sent = []

    async def stream(payload):
        sent.append(payload.request_context)
        yield "data: done\n\n"

    older = {"approval_level": "STRICT"}
    if changed:
        with pytest.raises(HTTPException) as blocked:
            await post(None, stream, older)
        assert blocked.value.status_code == 409
        assert changed in str(blocked.value.detail)
        assert not sent
        return
    response = await post(None, stream, older)
    assert [item async for item in response.body_iterator]
    # The chat saved no permission: the run is held to that, and the level
    # sent still applies.
    assert sent == [
        {
            "approval_level": "STRICT",
            "expected_session_backend": "qwenpaw",
            "expected_approval": "inherited",
        },
    ]

    class Ran:
        def __init__(self, **_):
            pass

        async def run(self, request):
            yield request.request_context["approval_level"]

    monkeypatch.setattr("qwenpaw.app.workspace.workspace.Runtime", Ran)
    assert await chat.dispatch(**sent[0]) == ["STRICT"]


@pytest.mark.parametrize(
    "queue, changed",
    [
        ("page", "before"),
        ("page", "meanwhile"),
        ("inbox", "before"),
        ("inbox", "meanwhile"),
    ],
)
@pytest.mark.parametrize("now", ["OFF", "cleared", "codex"])
async def test_a_queued_message_runs_as_its_chat_is_set_by_now(
    chat,
    post,
    monkeypatch,
    queue,
    changed,
    now,
):
    """It is not held to what its page showed when it was written."""
    await chat.choose("qwenpaw")
    await chat.choose("qwenpaw", approval_preset="STRICT")
    written = {
        "expected_session_backend": "qwenpaw",
        "expected_approval": "STRICT",
        "approval_level": "STRICT",
    }

    async def change():
        """The chat changes while the message waits, as from another tab."""
        if now == "codex":
            await chat.choose("codex")
        else:
            cleared = now == "cleared"
            preset = None if cleared else now
            await chat.choose("qwenpaw", approval_preset=preset)

    workspace = chat.workspace
    route = (console, "receive_channel")
    if queue == "inbox":
        route = (workspace, "deliver")
    register = getattr(*route)

    async def meanwhile(*args, **kwargs):
        # The message was admitted as the chat was until now.
        await change()
        return await register(*args, **kwargs)

    if changed == "before":
        await change()
    else:
        monkeypatch.setattr(*route, meanwhile)

    class Ran:
        def __init__(self, **_):
            pass

        async def run(self, request):
            yield request.request_context.get("approval_level")

    async def harness(backend, *_, **__):
        yield backend

    runtime = workspace.backend_runtime
    monkeypatch.setattr("qwenpaw.app.workspace.workspace.Runtime", Ran)
    monkeypatch.setattr(runtime, "stream", harness)
    monkeypatch.setattr(runtime, "resume_binding", AsyncMock())
    ran = []

    async def stream(payload):
        # The run reads the chat from the request that was queued.
        ran.extend([step async for step in workspace._stream_query(payload)])
        yield "data: done\n\n"

    if queue == "inbox":
        # The page sends what the message was written with, which may be
        # what the chat no longer is. An older page sends the level alone.
        level = {"approval_level": "STRICT"}
        named = written if changed == "before" else level
        receipt = await post(None, stream, named, queued=True)
        assert receipt.reason is None
        if run := workspace.sessions.active_run(chat.id):
            await run.wait()
    else:
        follows = {**written, "follows_chat_selection": True}
        response = await post(None, stream, follows)
        assert [item async for item in response.body_iterator]
    # A chat that cleared its permission runs with the Agent's: the level
    # the message was written with is not sent on.
    assert ran == [None if now == "cleared" else now]


@pytest.mark.parametrize("start", ["sent", "direct", "resumed"])
@pytest.mark.parametrize("harness", ["codex", "qwenpaw"])
async def test_a_reply_takes_input_as_the_harness_its_page_shows(
    chat,
    post,
    tmp_path,
    monkeypatch,
    harness,
    start,
):
    """A chat from before the choice of a Harness is bound by its history."""
    workspace, history = chat.workspace, HarnessChat(tmp_path)
    workspace.config.backend = "qwenpaw"
    if harness == "codex":
        history.write("old", "codex", "Q", "A", legacy=True)
    session = DatabaseSession(
        catalog=history.catalog,
        legacy_save_dir=str(tmp_path / "sessions"),
    )
    migrated = AsyncMock(wraps=session.ensure_legacy_migrated)
    monkeypatch.setattr(session, "ensure_legacy_migrated", migrated)
    workspace._service_manager.services.update(
        session=session,
        transcript_store=history.catalog,
    )
    answers = []

    async def steer(run):
        named = {
            "intent": "steer",
            "expected_run_id": run.run_id,
            "expected_session_backend": harness,
        }
        return await post(None, reply, named, queued=True)

    async def reply(*_, **__):
        run = workspace.sessions.active_run(chat.id)
        if start == "resumed" and not answers:
            answers.append(None)
            await post(None, reply, {"input_id": "waits"}, queued=True)
            workspace.sessions.pause_console_queue(chat.id)
        else:
            assert bool(run.inbox) is (harness == "qwenpaw")
            answers.append(await steer(run))
        yield "data: done\n\n"

    monkeypatch.setattr(workspace.backend_runtime, "stream", reply)
    monkeypatch.setattr("qwenpaw.app.workspace.workspace.Runtime.run", reply)
    with closing(history.catalog):
        assert (await chat.view())["effective_harness"] == harness
        migrated.reset_mock()
        if start == "direct":
            request = AgentRequest(**CHAT, input=[], request_context={})
            assert [s async for s in workspace.stream_query(request)]
        else:
            named = {"expected_session_backend": harness}
            sent = await post(None, reply, named)
            assert [item async for item in sent.body_iterator]
        if start == "resumed":
            await console.resume_console_queue(
                chat.id,
                "waits",
                SimpleNamespace(app=SimpleNamespace(state=None)),
            )
            await workspace.sessions.active_run(chat.id).wait()
    # The binding is read from the history once it is imported.
    migrated.assert_awaited_with(**CHAT)
    answer = answers[-1]
    if harness == "qwenpaw":
        assert answer.disposition == "steer_accepted"
    else:
        assert answer.disposition == "rejected"
        assert answer.reason == "run_not_accepting_steering"


async def test_a_reply_takes_input_as_its_chat_is_set_when_it_registers(
    chat,
    post,
    monkeypatch,
):
    """A message that follows its chat may find another Harness by then."""
    await chat.choose("qwenpaw")
    admit = chat.workspace.sessions.admit

    async def meanwhile(*args, **kwargs):
        # Another tab switches the chat once the message was admitted.
        await chat.choose("codex")
        return await admit(*args, **kwargs)

    monkeypatch.setattr(chat.workspace.sessions, "admit", meanwhile)
    inboxes = []

    async def reply(_):
        inboxes.append(chat.workspace.sessions.active_run(chat.id).inbox)
        yield "data: done\n\n"

    monkeypatch.setattr(
        chat.workspace.backend_runtime,
        "resume_binding",
        AsyncMock(),
    )
    sent = await post(None, reply, {"follows_chat_selection": True})
    assert [item async for item in sent.body_iterator]
    assert inboxes == [None]


async def test_a_decision_review_needs_the_built_in_agent(
    chat,
    tmp_path,
    monkeypatch,
):
    """JEV runs as STRICT in an older chat that is bound to a Harness."""
    workspace, history = chat.workspace, HarnessChat(tmp_path)
    workspace.config.backend = "qwenpaw"
    history.write("old", "codex", "Q", "A", legacy=True)
    workspace._service_manager.services.update(
        transcript_store=history.catalog,
    )
    config = workspace.config
    monkeypatch.setattr(console, "load_agent_config", lambda _: config)
    monkeypatch.setattr(
        console,
        "decision_model_configured",
        lambda _, harness: harness == "qwenpaw",
    )
    context = {"approval_level": "JEV"}
    with closing(history.catalog):
        await console._guard_decision_approval(
            workspace,
            context,
            await workspace.chat_manager.get_chat(chat.id),
        )
    assert context == {"approval_level": "STRICT"}


async def test_what_a_queued_message_names_for_another_harness_is_left_out(
    chat,
    specs,
    monkeypatch,
):
    plain = HarnessCapabilities()
    specs["plain"] = HarnessSpec("plain", "Plain", lambda *_: None, plain)
    chat.workspace.config.backend = "plain"

    async def harness(backend, request, settings, **_):
        yield settings.get("model")

    monkeypatch.setattr(chat.workspace.backend_runtime, "stream", harness)
    named = {
        "expected_session_backend": "codex",
        "backend_controls": {"model": "old"},
    }
    with pytest.raises(ValueError, match="Harness changed"):
        await chat.dispatch(**named)
    assert await chat.dispatch(**named, follows_chat_selection=True) == [None]
    # What it names for the Harness that runs it applies, as it does for a
    # message sent by hand.
    named["expected_session_backend"] = "plain"
    assert await chat.dispatch(**named, follows_chat_selection=True) == ["old"]


async def test_a_send_that_names_its_harness_alone_is_checked_as_it_registers(
    chat,
    post,
    specs,
    monkeypatch,
):
    """A Harness without permissions of its own has none to expect."""
    plain = HarnessCapabilities()
    specs["plain"] = HarnessSpec("plain", "Plain", lambda *_: None, plain)
    chat.workspace.config.backend = "plain"
    register = console.receive_channel

    async def meanwhile(*args, **kwargs):
        # Another tab changes the chat once the message was admitted.
        await chat.choose("qwenpaw")
        return await register(*args, **kwargs)

    monkeypatch.setattr(console, "receive_channel", meanwhile)
    stream = AsyncMock()
    with pytest.raises(HTTPException) as blocked:
        await post(None, stream, {"expected_session_backend": "plain"})
    assert blocked.value.status_code == 409
    assert "Harness" in str(blocked.value.detail)
    stream.assert_not_called()


@pytest.mark.parametrize("saved", ["JEV", "STRICT"])
async def test_an_older_page_without_a_decision_model_is_judged_as_it_shows(
    chat,
    post,
    monkeypatch,
    saved,
):
    await chat.choose("qwenpaw")
    await chat.choose("qwenpaw", approval_preset=saved)
    config = chat.workspace.config
    monkeypatch.setattr(console, "load_agent_config", lambda _: config)
    monkeypatch.setattr(console, "decision_model_configured", lambda *_: False)
    sent = []

    async def stream(payload):
        sent.append(payload.request_context)
        yield "data: done\n\n"

    # The page shows JEV, which runs as STRICT without a decision model. The
    # chat's permission is compared with what the page shows.
    older = {"approval_level": "JEV"}
    if saved == "JEV":
        response = await post(None, stream, older)
        assert [item async for item in response.body_iterator]
        assert sent[0]["approval_level"] == "STRICT"
        assert sent[0]["expected_approval"] == "JEV"
        return
    with pytest.raises(HTTPException) as blocked:
        await post(None, stream, older)
    assert blocked.value.detail["code"] == "harness_approval_changed"
    assert blocked.value.detail["effective_approval"] == "STRICT"
    assert not sent
