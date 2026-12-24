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
    HarnessApprovalPreview,
    HarnessSwitchPreview,
    SessionBackendUpdate,
    check_harness_admission,
    get_chat_harness,
    get_harness_admission,
    preview_chat_approval,
    preview_chat_harness,
    save_session_backend,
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
    HarnessModel,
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

    assert resolve().key == "inherited"
    assert resolve().settings == {}
    settings["sandbox"] = "read-only"
    assert resolve().key.startswith("custom:")
    assert resolve().settings == {"sandbox": "read-only"}
    removed = {"harness_settings": {"codex": {"approval_preset": "read-only"}}}
    prior = resolve_approval(profile, "codex", presets, removed)
    assert prior.key == "unavailable"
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
        backend_settings={
            "sandbox": "workspace-write",
            "approval_policy": "on-request",
            "approvals_reviewer": "user",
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


async def test_native_preview_is_display_only(chat, tmp_path):
    ws = chat.workspace
    ws.config.backend_settings.clear()
    ws.backend_runtime.call = AsyncMock(return_value="read-only")
    other = tmp_path / "draft"
    other.mkdir()
    draft = HarnessApprovalPreview(backend="codex", project_dir=str(other))
    assert await preview_chat_approval(draft, ws) == {"mode": "read-only"}
    assert ws.backend_runtime.call.call_args.kwargs["cwd"] == other

    draft.chat_id = chat.id
    assert await preview_chat_approval(draft, ws) == {"mode": "read-only"}
    assert ws.backend_runtime.call.call_args.kwargs["cwd"] == tmp_path
    assert (await chat.view())["effective_approval"] == "inherited"
    await chat.choose("codex", approval_preset="auto")
    assert await preview_chat_approval(draft, ws) == {"mode": "auto"}
    assert ws.backend_runtime.call.await_count == 2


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
    with pytest.raises(HTTPException) as removed:
        await migrate("read-only")
    assert removed.value.status_code == 422
    assert await chat.view() == before
    settings = chat.workspace.config.backend_settings
    settings["approvals_reviewer"] = "auto_review"
    assert (await chat.view())["effective_approval"] == "auto"
    restored = await migrate("ask")
    assert restored["backend_id"] is None
    assert restored["settings"]["codex"]["approval_preset"] == "ask"
    assert await migrate("full-access") == restored
    # A late migration must not undo a more recent explicit selection.
    changed = await chat.choose("codex", approval_preset="auto")
    assert await migrate("ask") == changed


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
    chat, monkeypatch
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
                "qwenpaw", settings=settings, expected_switch=expected
            )
        assert blocked.value.status_code == 409
        assert blocked.value.detail["code"] == "harness_switch_changed"
        assert await chat.view() == view


async def test_first_message_persists_all_draft_choices(chat, monkeypatch):
    chat.workspace._service_manager.services.update(
        session=SimpleNamespace(ensure_legacy_migrated=AsyncMock()),
    )
    monkeypatch.setattr(
        "qwenpaw.app.chats.api._chat_fork_state",
        AsyncMock(return_value={"has_history": False, "binding": None}),
    )
    await save_session_backend(
        chat.workspace,
        await chat.workspace.chat_manager.get_chat(chat.id),
        SessionBackendUpdate(
            backend_id="codex",
            settings={"approval_preset": "auto"},
            draft_settings={"qwenpaw": {"approval_preset": "STRICT"}},
        ),
        if_unset=True,
    )
    assert (await chat.view())["effective_approval"] == "auto"
    assert (await chat.choose("qwenpaw"))["effective_approval"] == "STRICT"


async def test_removed_permission_blocks_sending_until_changed(chat):
    await chat.workspace.chat_manager.set_session_backend(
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


async def test_dispatch_uses_tighter_current_permissions_even_with_controls(
    chat,
):
    context = {
        "expected_session_backend": "codex",
        "expected_approval": "auto",
        "backend_controls": "full-access",
    }
    result = await chat.admit("auto", expected="codex")
    assert result["effective_approval"] == "ask"

    async def stream(backend, request, settings, **kwargs):
        yield settings

    chat.workspace.backend_runtime.stream = stream
    assert await chat.dispatch(**context) == [
        {
            "sandbox": "workspace-write",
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
        await chat.choose("codex", approval_preset="auto")

    if during_admission:
        runtime = chat.workspace.backend_runtime
        monkeypatch.setattr(runtime, "resume_binding", widen)
    else:
        await widen()

    # Either the page is stale, or the permission was tightened at admission
    # and widened again just before the tracker registers this run.
    stream = AsyncMock()
    with pytest.raises(HTTPException) as blocked:
        await post("auto" if during_admission else "ask", stream)
    assert blocked.value.status_code == 409
    assert blocked.value.detail["code"] == "harness_approval_changed"
    assert blocked.value.detail["effective_approval"] == "auto"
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
