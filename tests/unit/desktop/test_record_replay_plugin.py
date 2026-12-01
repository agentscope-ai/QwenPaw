"""Exercise the distributed recording plugin through the SDK 1.2 lifecycle."""

import asyncio
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.plugins import PluginContext
from qwenpaw.plugins.compliance import check_plugin
from qwenpaw.plugins.providers import ModelInfo, ModelChunk, ProviderSpec
from qwenpaw.plugins.messages import ContentBlock
from qwenpaw.plugins.testing import PluginTestHost
from record_replay.session_store import RecordingStore
from test_event_stream_recorder import _FakeClient
from test_event_stream_ingestor import _artifact, _event

PLUGIN_ID = "record-and-replay"
PREFIX = "/api/" + PLUGIN_ID
PLUGIN_DIR = Path(__file__).resolve().parents[3] / "plugins/bundle" / PLUGIN_ID


@pytest.fixture
async def installed(tmp_path, monkeypatch):
    source = tmp_path / PLUGIN_ID
    shutil.copytree(
        PLUGIN_DIR,
        source,
        ignore=shutil.ignore_patterns("frontend", "native", "__pycache__"),
    )
    report = check_plugin(source)
    assert not report.findings, report.findings
    assert report.declared_sdk_version == "1.2.0"
    clients = []

    def native(_context):
        client = _FakeClient(tmp_path / "staging")
        clients.append(client)
        return client

    on_activate = PluginContext.on_activate

    def install_native_fixture(context, callback):
        if context.plugin_id == PLUGIN_ID:
            module = sys.modules[callback.__module__]
            monkeypatch.setattr(module, "EventStreamClient", native)
        return on_activate(context, callback)

    monkeypatch.setattr(PluginContext, "on_activate", install_native_fixture)
    async with PluginTestHost(tmp_path / "host") as host:
        result = await host.install(source)
        assert result.ok, result.errors

        def plugin_module():
            entry = host._loader.get_loaded_plugin(PLUGIN_ID).instance
            return sys.modules[type(entry).__module__]

        def platform(name):
            monkeypatch.setattr(
                plugin_module(),
                "platform",
                SimpleNamespace(mac_ver=lambda: ("14.0", (), "")),
            )
            monkeypatch.setattr(
                plugin_module(), "sys", SimpleNamespace(platform=name)
            )

        platform("darwin")

        async def request(method, path, **kwargs):
            return await host.request(
                method, PREFIX + path, workspace_id="agent", **kwargs
            )

        yield SimpleNamespace(
            host=host,
            request=request,
            clients=clients,
            workspace=host.root / "workspaces/agent",
            module=plugin_module,
            platform=platform,
        )


async def test_config_update_interrupts_capture_and_reopens_same_plugin(
    installed,
):
    s = installed
    original = s.module().plugin
    started = await s.request("POST", "/start")
    assert started.status == 200, started.text
    recording_id = started.json()["recording"]["recording_id"]
    assert (await s.request("POST", "/pause")).status == 200
    old = s.clients[-1]
    updated = await s.host.update_config(PLUGIN_ID, {"revision": 1})
    assert updated.ok, updated.errors
    assert s.module().plugin is original
    assert old.closed and "event_stream.cancel" in old.calls
    assert (
        RecordingStore(s.workspace).get(recording_id).state.value
        == "interrupted"
    )
    assert (await s.request("POST", "/start")).status == 200
    assert s.clients[-1] is not old
    old = s.clients[-1]
    report = await s.host.reload(PLUGIN_ID)
    assert report.ok, report.errors
    s.platform("darwin")
    assert old.closed and "event_stream.cancel" in old.calls
    assert (await s.request("GET", "/status")).json()["state"] == "idle"
    assert (await s.request("POST", "/start")).status == 200


async def test_feature_preference_survives_config_reload_and_plugin_disable(
    installed,
):
    s = installed
    assert (
        await s.request("PUT", "/feature", json={"enabled": False})
    ).status == 200
    assert s.clients[-1].closed
    assert (await s.request("POST", "/start")).status == 403
    assert (await s.host.update_config(PLUGIN_ID, {"revision": 2})).ok
    assert (await s.host.set_enabled(PLUGIN_ID, False)).ok
    assert (await s.request("GET", "/feature")).status == 404
    assert (await s.host.set_enabled(PLUGIN_ID, True)).ok
    s.platform("darwin")
    assert not (await s.request("GET", "/feature")).json()["enabled"]
    assert not s.clients[-1].calls
    enabled = await s.request("PUT", "/feature", json={"enabled": True})
    assert enabled.status == 200 and enabled.json()["enabled"]
    assert (await s.request("POST", "/start")).status == 200
    marker = s.workspace / "skills/existing/SKILL.md"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("existing skill")
    removed = await s.host.uninstall(PLUGIN_ID)
    assert removed.clean and removed.quiescent
    assert s.clients[-1].closed
    assert marker.read_text() == "existing skill"
    assert (await s.request("GET", "/status")).status == 404


async def test_disable_cancels_inflight_generation(installed, monkeypatch):
    s = installed
    entered = asyncio.Event()

    async def waiting(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(s.module().DesktopLearningService, "generate", waiting)
    pending = asyncio.create_task(
        s.request(
            "POST",
            "/learn/generate",
            json={
                "consent_token": "00000000-0000-0000-0000-000000000000",
                "consent": True,
            },
        )
    )
    await asyncio.wait_for(entered.wait(), 5)
    assert (
        await s.request("PUT", "/feature", json={"enabled": False})
    ).status == 200
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert s.clients[-1].closed
    assert (await s.request("GET", "/status")).status == 403


async def test_disable_while_resolving_workspace(installed, monkeypatch):
    s = installed
    entered = asyncio.Event()
    from qwenpaw.plugins.resources import ResourceScope

    original = ResourceScope.run_sync

    async def wait_for_directory(self, operation, *args, **kwargs):
        if getattr(operation, "__module__", "") == s.module().__name__:
            entered.set()
            await asyncio.Event().wait()
        return await original(self, operation, *args, **kwargs)

    monkeypatch.setattr(ResourceScope, "run_sync", wait_for_directory)
    pending = asyncio.create_task(s.request("POST", "/start"))
    await asyncio.wait_for(entered.wait(), 5)
    assert (
        await s.request("PUT", "/feature", json={"enabled": False})
    ).status == 200
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert s.clients[-1].calls == []


async def test_platform_permission_and_validation(installed):
    s = installed
    s.clients[-1].available = AsyncMock(return_value=False)
    assert not (await s.request("GET", "/status")).json()["available"]
    assert (await s.request("POST", "/start")).status == 503
    s.platform("linux")
    assert not (await s.request("GET", "/feature")).json()[
        "supported_platform"
    ]
    assert (await s.request("POST", "/start")).status == 503
    assert (
        await s.request("PUT", "/feature", json={"enabled": "true"})
    ).status == 422
    assert not s.clients[-1].calls


async def test_corrupt_preference_and_write_failure_fail_closed(
    installed, monkeypatch
):
    s = installed
    storage = s.host.context(PLUGIN_ID).storage
    await storage.awrite_bytes("feature.json", b"[invalid")
    assert (await s.host.reload(PLUGIN_ID)).ok
    s.platform("darwin")
    assert not (await s.request("GET", "/feature")).json()["enabled"]
    assert (
        await s.request("PUT", "/feature", json={"enabled": True})
    ).status == 200
    assert (await s.request("POST", "/start")).status == 200
    monkeypatch.setattr(
        s.host.context(PLUGIN_ID).storage,
        "awrite_json",
        AsyncMock(side_effect=OSError("disk failure")),
    )
    assert (
        await s.request("PUT", "/feature", json={"enabled": False})
    ).status == 503
    assert s.clients[-1].closed
    assert (await s.request("GET", "/status")).status == 403


class DraftProvider:
    def __init__(self):
        self.invocations = []

    def register(self, context):
        context.register_provider(
            ProviderSpec(
                "draft-provider",
                "Draft provider",
                self.generate,
                models=(ModelInfo("draft-model", "Draft model"),),
                require_api_key=False,
            )
        )

    async def generate(self, ctx, request):
        self.invocations.append(request.model_id)
        envelope = json.loads(request.messages[-1].content[0].text)
        event = envelope["events"][0]
        data = {
            "name": "repeat-scroll",
            "description": "Repeat a reviewed scroll.",
            "goal": envelope["intent"]["goal"],
            "steps": [
                {
                    "source_event_id": event["evidence_id"],
                    "locator": event["locator"],
                    "action": event["type"],
                    "instruction": "Scroll the reviewed view.",
                    "verification": "Verify the intended result.",
                }
            ],
        }
        yield ModelChunk(
            (
                ContentBlock(
                    type="tool_call",
                    id="draft",
                    name="submit_skill_draft",
                    arguments=json.dumps(data),
                ),
            ),
            is_last=True,
        )


async def test_record_review_generate_and_create_workspace_skill(installed):
    s = installed
    started = await s.request("POST", "/start")
    recording_id = started.json()["recording"]["recording_id"]
    client = s.clients[-1]
    artifact = _artifact(
        client.artifact_root,
        recording_id,
        [_event(0, "scroll", {"delta_y": 1})],
    )
    stop = {
        key: getattr(artifact, key)
        for key in (
            "events_ref",
            "metadata_ref",
            "event_count",
            "dropped_event_count",
            "last_seq",
            "sha256",
        )
    }
    native_request = client.request

    async def receive(method, params=None, **kwargs):
        result = await native_request(method, params, **kwargs)
        return {**result, **stop} if method == "event_stream.stop" else result

    client.request = receive
    assert (await s.request("POST", "/pause")).status == 200
    assert (await s.request("POST", "/resume")).status == 200
    stopped = await s.request("POST", "/stop")
    assert stopped.status == 200, stopped.text
    assert (
        stopped.json()["last_recording"]["state"] == "completed"
    ), stopped.text
    evidence = {"recording_id": recording_id}
    review = await s.request("POST", "/learn/review", json=evidence)
    assert review.json()["events"][0]["source_sequences"] == [0]

    provider = s.host.root.parent / "draft-provider"
    provider.mkdir()
    (provider / "plugin.json").write_text(
        json.dumps(
            {
                "id": "draft-provider",
                "name": "Draft provider",
                "version": "1.0.0",
                "entry": {"backend": "plugin.py"},
                "sdk": {"version": "1.2.0", "capabilities": ["providers"]},
            }
        )
    )
    (provider / "plugin.py").write_text(
        "from test_record_replay_plugin import DraftProvider\nplugin = DraftProvider()\n"
    )
    await s.host.load(provider)
    invocations = s.host._loader.get_loaded_plugin(
        "draft-provider"
    ).instance.invocations
    await s.host.configure_chat_model(
        "draft-provider", "draft-model", workspace_id="agent"
    )
    preview = await s.request(
        "POST", "/learn/prepare", json={**evidence, "goal": "Repeat a scroll"}
    )
    assert preview.status == 200, preview.text
    assert preview.json()["model_target"]["model"] == "draft-model"
    assert not invocations
    consent = {
        "consent_token": preview.json()["consent_token"],
        "consent": True,
    }
    assert (await s.host.update_config(PLUGIN_ID, {"revision": 2})).ok
    assert (
        await s.request("POST", "/learn/generate", json=consent)
    ).status == 403
    preview = await s.request(
        "POST", "/learn/prepare", json={**evidence, "goal": "Repeat a scroll"}
    )
    consent["consent_token"] = preview.json()["consent_token"]
    drafted = await s.request("POST", "/learn/generate", json=consent)
    assert drafted.status == 200, drafted.text
    assert invocations == ["draft-model"]
    assert (
        await s.request("POST", "/learn/generate", json=consent)
    ).status == 403
    draft = drafted.json()
    approved = {key: draft[key] for key in ("draft_id", "name", "content")}
    saved = await s.request(
        "POST", "/learn/approve", json={**approved, "approved": True}
    )
    assert saved.status == 200, saved.text
    # Mount the stock skill endpoint, as in the released console host.
    from qwenpaw.app.routers.skills import router as skills_router

    s.host._http_app.include_router(skills_router, prefix="/api")
    s.host._workspace_manager.note_agent_config_changed = lambda _: None
    s.host._workspace_manager.reload_agent = AsyncMock(return_value=True)
    result = await s.host.request(
        "POST",
        "/api/skills",
        workspace_id="agent",
        headers={"X-Agent-Id": "agent"},
        json={**saved.json(), "enable": True},
    )
    assert result.status == 200, result.text
    assert result.json()["created"]
    assert (
        await s.request("DELETE", "/learn/draft/" + draft["draft_id"])
    ).status == 200
    assert (
        s.workspace / "skills/repeat-scroll/SKILL.md"
    ).read_text() == draft["content"]
    assert (
        await s.request("GET", "/learn/draft/" + recording_id)
    ).json() is None
