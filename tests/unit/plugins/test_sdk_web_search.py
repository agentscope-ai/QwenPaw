# -*- coding: utf-8 -*-
"""Production loader and public search contract."""

import json
import shutil

import pytest

from qwenpaw.plugins.testing import PluginTestHost
from qwenpaw.plugins.web_search import WebSearchRequest, WebSearchResult


def _search_source(tmp_path, *, frontend=False):
    """Build a disposable provider for the production loader tests."""
    source = tmp_path / "test-search"
    source.mkdir()
    manifest = {
        "id": source.name,
        "name": "Test Search",
        "version": "1.0.0",
        "type": "general",
        "entry": {"backend": "plugin.py"},
        "sdk": {"version": "1.3.0", "capabilities": ["web_search"]},
        "meta": {"web_search": [{"id": "example"}]},
    }
    if frontend:
        manifest["entry"]["frontend"] = "index.js"
        (source / "index.js").write_text("export default {}", encoding="utf-8")
    (source / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (source / "plugin.py").write_text(
        """
from qwenpaw.plugins.web_search import WebSearchResult, WebSearchSpec


class Plugin:
    def register(self, ctx):
        ctx.register_web_search(WebSearchSpec(
            "example", "Test Search", self.search,
            config_fields=({
                "name": "language", "type": "select", "label": "Language",
                "options": ["auto", "zh", "en"], "default": "auto",
            },),
        ))

    async def search(self, ctx, request):
        return [WebSearchResult(
            request.query, "https://example.com/", ctx.settings["language"],
        )]


plugin = Plugin()
""",
        encoding="utf-8",
    )
    return source


@pytest.mark.parametrize("with_backend", [False, True])
async def test_search_requires_backend(tmp_path, with_backend):
    from qwenpaw.plugins.compliance import check_plugin
    from qwenpaw.plugins.errors import SDKError
    from qwenpaw.plugins.registry import PluginRegistry

    source = _search_source(tmp_path, frontend=True)
    if not with_backend:
        path = source / "plugin.json"
        manifest = json.loads(path.read_text())
        del manifest["entry"]["backend"]
        (source / "plugin.py").unlink()
        path.write_text(json.dumps(manifest), encoding="utf-8")
    report = check_plugin(source)
    async with PluginTestHost(tmp_path / "host") as host:
        if with_backend:
            assert report.ok, report.findings
            assert (await host.install(source)).status == "active"
            assert PluginRegistry().get_web_search_backend("example")
        else:
            assert not report.ok
            assert any("entry.backend" in f.message for f in report.findings)
            with pytest.raises(SDKError, match="entry.backend"):
                await host.install(source)
            assert not PluginRegistry().get_web_search_backends()
            assert not host._loader.get_loaded_plugin(source.name)


async def test_search_missing_backend_file_on_startup(tmp_path):
    from qwenpaw.plugins.registry import PluginRegistry

    source = _search_source(tmp_path, frontend=True)
    (source / "plugin.py").unlink()
    async with PluginTestHost(tmp_path / "host") as host:
        _, manifest = host._loader.read_source_manifest(source)
        record = await host._loader.load_plugin(manifest, source)
        assert record.status == "failed"
        assert any("entry.backend" in msg for msg in record.diagnostics)
        assert not PluginRegistry().get_web_search_backends()


async def test_search_agent_errors(tmp_path):
    from types import SimpleNamespace

    from qwenpaw.agents.tools.websearch import factory
    from qwenpaw.app.routers import tools

    async with PluginTestHost(tmp_path / "host") as host:
        workspace = await host._workspace("alpha")
        root = factory.get_config_path()
        data = json.loads(root.read_bytes())
        request = SimpleNamespace(
            state=SimpleNamespace(),
            headers={"X-Agent-Id": "missing"},
            app=SimpleNamespace(
                state=SimpleNamespace(
                    multi_agent_manager=host._workspace_manager,
                ),
            ),
        )

        async def assert_status(status):
            body = tools.ToolConfigUpdate(config={"provider": "tavily"})
            for call, args in (
                (tools.list_tools, (request,)),
                (tools.get_tool_config, ("web_search", request)),
                (tools.update_tool_config, ("web_search", body, request)),
            ):
                with pytest.raises(tools.HTTPException) as error:
                    await call(*args)
                assert error.value.status_code == status

        await assert_status(404)
        request.state.agent_id = "alpha"
        profile = workspace.workspace_dir / "agent.json"
        profile.write_text('{"id":"alpha","name":"Alpha"}', encoding="utf-8")
        data["agents"]["profiles"]["alpha"]["enabled"] = False
        root.write_text(json.dumps(data), encoding="utf-8")
        await assert_status(403)
        data["agents"]["profiles"]["alpha"]["enabled"] = True
        root.write_text(json.dumps(data), encoding="utf-8")
        profile.unlink()
        await assert_status(503)
        assert not profile.exists()
        root.write_text("{", encoding="utf-8")
        del request.state.agent_id
        await assert_status(503)
        assert root.read_text() == "{"


async def test_search_registration_and_unload(tmp_path):
    source = _search_source(tmp_path)
    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(source)
        request = WebSearchRequest("offline")
        assert await host.web_search(
            "example",
            request,
            settings={"language": "zh"},
        ) == [WebSearchResult("offline", "https://example.com/", "zh")]
        assert (await host.unload(source.name)).quiescent
        with pytest.raises(RuntimeError):
            await host.web_search("example", request)


async def test_install_switch_disable_and_resume(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from qwenpaw.agents.tools.web_search import web_search
    from qwenpaw.agents.tools.websearch import factory
    from qwenpaw.app import agent_context
    from qwenpaw.app.routers import tools
    from qwenpaw.config.config import load_agent_config
    from qwenpaw.config.context import current_workspace_dir

    source = _search_source(tmp_path)
    async with PluginTestHost(tmp_path / "host") as host:
        await host.install(source)
        workspace = await host._workspace("alpha")
        load_agent_config("alpha")
        request = SimpleNamespace(
            state=SimpleNamespace(agent_id="alpha"),
            app=SimpleNamespace(
                state=SimpleNamespace(plugin_loader=host._loader),
            ),
        )

        async def current(_request, *, agent_id):
            assert agent_id == "alpha"
            return workspace

        monkeypatch.setattr(agent_context, "get_agent_for_request", current)
        monkeypatch.setattr(factory, "get_current_agent_id", lambda: "alpha")
        token = current_workspace_dir.set(workspace.workspace_dir)
        try:
            data = dict(provider="example", provider_plugin_id=source.name)
            listing = await tools.list_tools(request)
            card = next(row for row in listing if row.name == "web_search")
            assert card.web_search_current.id == "anysearch"
            assert card.web_search_backends[-1].plugin_id == source.name
            assert "language" not in str(card.model_dump())
            form = await tools.get_tool_config("web_search", request, **data)
            assert form["values"] == {"language": "auto"}
            body = tools.ToolConfigUpdate(
                config=dict(
                    **data,
                    values={"language": "zh"},
                    secret_changes={},
                ),
            )

            async def fail(*_args):
                raise OSError

            with monkeypatch.context() as patch:
                patch.setattr(tools, "update_agent_config_async", fail)
                with pytest.raises(tools.HTTPException) as partial:
                    await tools.update_tool_config("web_search", body, request)
                assert partial.value.detail["settings_saved"]
                assert partial.value.detail["selection_saved"] is False
            current = await tools.get_tool_config("web_search", request)
            assert current["provider"] == "anysearch"
            retry = tools.ToolConfigUpdate(
                config=dict(
                    **data,
                    values={},
                    secret_changes={},
                ),
            )
            saved = await tools.update_tool_config(
                "web_search",
                retry,
                request,
            )
            assert saved["status"] == "success"
            assert "revision" not in saved and "revision" not in form
            body.config["secret_changes"] = {"language": "en"}
            with pytest.raises(tools.HTTPException) as error:
                await tools.update_tool_config("web_search", body, request)
            assert error.value.status_code == 409
            adapter = factory.bind("example", source.name)
            assert adapter.active
            expected = "[1] offline\n    URL: https://example.com/\n    zh"
            assert (await web_search(" offline ")).content[0].text == expected
            await host.set_enabled(source.name, False)
            assert not adapter.active
            assert "unavailable" in (await web_search("q")).content[0].text
            form = await tools.get_tool_config("web_search", request)
            assert form["status"] == "disabled"
            await host.set_enabled(source.name, True)
            assert not adapter.active
            assert (await web_search("offline")).content[0].text == expected
            await host.uninstall(source.name)
            missing = await tools.get_tool_config("web_search", request)
            assert missing["status"] == "missing"
            await host.install(source)
            assert (await web_search("offline")).content[0].text == expected
        finally:
            current_workspace_dir.reset(token)


@pytest.mark.parametrize("value", [False, 0, [], None, "unknown"])
def test_invalid_selection(value):
    from qwenpaw.agents.tools.websearch.factory import identity

    with pytest.raises(ValueError):
        identity({"provider": value})
    with pytest.raises(ValueError):
        identity({"provider_plugin_id": "test-search"})
    with pytest.raises(ValueError):
        identity({"provider": "tavily", "provider_plugin_id": "other"})
    assert identity({"provider": "  "}) == ("anysearch", None)
    assert identity({"provider": " Tavily "}) == ("tavily", None)


async def test_missing_file_never_recreates_or_dispatches(
    tmp_path,
    monkeypatch,
):
    from unittest.mock import AsyncMock
    from qwenpaw.agents.tools.web_search import web_search
    from qwenpaw.agents.tools.websearch import factory

    async with PluginTestHost(tmp_path / "host") as host:
        workspace = await host._workspace("alpha")
        monkeypatch.setattr(factory, "get_current_agent_id", lambda: "alpha")
        calls = AsyncMock()
        for _, provider in factory.BUILTINS.values():
            monkeypatch.setattr(provider, "search", calls)
        path = workspace.workspace_dir / "agent.json"
        path.unlink(missing_ok=True)
        assert "configuration" in (await web_search("private")).content[0].text
        assert "empty" in (await web_search("  ")).content[0].text
        assert not path.exists()
        calls.assert_not_called()


@pytest.mark.parametrize(
    "ids",
    [
        ["anysearch"],
        ["tavily"],
        ["firecrawl"],
        ["../example"],
        ["example", "example"],
        ["example", "second"],
        [],
    ],
)
async def test_invalid_manifest_rollback(tmp_path, ids):
    from qwenpaw.plugins.registry import PluginRegistry

    source = _search_source(tmp_path)
    path = source / "plugin.json"
    data = json.loads(path.read_text())
    data["meta"]["web_search"] = [{"id": name} for name in ids]
    path.write_text(json.dumps(data))
    async with PluginTestHost(tmp_path / "host") as host:
        with pytest.raises(RuntimeError):
            await host.load(source)
        assert not PluginRegistry().get_web_search_backends()


async def test_search_contract_and_cancel(tmp_path):
    import asyncio
    from qwenpaw.plugins._web_search import InvalidSearchResult

    source = _search_source(tmp_path)
    path = source / "plugin.py"
    path.write_text(
        """
import asyncio
from qwenpaw.plugins.web_search import WebSearchSpec, WebSearchResult

class Plugin:
    def register(self,ctx):
        ctx.register_web_search(WebSearchSpec(
            "example","Example", self.search,timeout=0.1,
        ))

    async def search(self,ctx,request):
        if request.query=="bad":
            return [WebSearchResult("title",None)]
        await asyncio.sleep(10)

plugin=Plugin()
""",
    )
    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(source)
        with pytest.raises(InvalidSearchResult):
            await host.web_search("example", WebSearchRequest("bad"))
        request = WebSearchRequest("wait")
        with pytest.raises(TimeoutError):
            await host.web_search("example", request)
        task = asyncio.create_task(host.web_search("example", request))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert host.resource_snapshot("test-search")["active_calls"] == 0


async def test_grouped_record_and_isolation(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import patch

    from qwenpaw.agents.tools.websearch.credentials import (
        InvalidSettings,
        SettingsConflict,
        plugin_settings,
    )
    from qwenpaw.drivers.credentials.store import AsyncCredentialStore
    from qwenpaw.drivers.credentials.types import CredentialRecord
    from qwenpaw.drivers.errors import DriverCardError
    from qwenpaw.security import secret_store

    monkeypatch.setenv("QWENPAW_DISABLE_KEYRING", "1")
    monkeypatch.setattr(secret_store, "_get_secret_dir", lambda: tmp_path)
    monkeypatch.setattr(secret_store, "_cached_master_key", None)
    fields = (
        dict(name="provider", type="text", required=True),
        dict(name="api", type="password", required=True),
        dict(name="extra", type="password"),
    )
    spec = SimpleNamespace(id="example", config_fields=fields)
    adapter = SimpleNamespace(plugin_id="first", spec=spec, active=True)
    store = AsyncCredentialStore(tmp_path / "credentials.yaml")

    async def save(public, secret):
        return await plugin_settings(
            store,
            adapter,
            changes=dict(
                values=public,
                secret_changes=secret,
            ),
        )

    first = {"provider": "first"}
    keys = {"api": "alpha", "extra": "other"}
    await save(first, keys)
    with pytest.raises(InvalidSettings):
        await save({}, {"api": ""})
    form = await plugin_settings(store, adapter, form=True)
    assert form["values"] == first
    assert set(form["configured_secrets"]) == set(keys)
    assert "alpha" not in str(form)
    await store.put(CredentialRecord(ref="other", kind="static"))
    settings = await save({}, {"extra": ""})
    assert settings == {**first, "api": "alpha"}
    with patch("os.replace", side_effect=OSError):
        with pytest.raises(DriverCardError):
            await save({"provider": "new"}, {"api": "new"})
    assert await plugin_settings(store, adapter) == settings
    spec.config_fields = (fields[0], dict(name="api", type="text"))
    assert (await plugin_settings(store, adapter, form=True))[
        "reset_fields"
    ] == ["api"]
    with pytest.raises(SettingsConflict):
        await save({}, keys)
    spec.config_fields = fields
    adapter.plugin_id = "second"
    assert (await plugin_settings(store, adapter, form=True))["values"] == {}
    adapter.plugin_id = "first"
    await store.delete("tool/web_search/plugins/first/example")
    assert (await plugin_settings(store, adapter, form=True))["values"] == {}
    assert await save(first, keys) == {**first, **keys}


async def test_concurrent_agents(tmp_path, monkeypatch):
    import asyncio
    from qwenpaw.agents.tools.web_search import web_search
    from qwenpaw.agents.tools.websearch.credentials import plugin_settings
    from qwenpaw.agents.tools.websearch.factory import bind
    from unittest.mock import AsyncMock
    from qwenpaw.agents.memory.proactive import proactive_responder as task
    from qwenpaw.config.config import update_agent_config_async
    from qwenpaw.drivers.credentials.store import AsyncCredentialStore
    from qwenpaw.security import secret_store

    monkeypatch.setenv("QWENPAW_DISABLE_KEYRING", "1")
    monkeypatch.setattr(secret_store, "_get_secret_dir", lambda: tmp_path)
    monkeypatch.setattr(secret_store, "_cached_master_key", None)
    source = _search_source(tmp_path)
    path = source / "plugin.py"
    path.write_text(
        """
import asyncio
from qwenpaw.plugins.web_search import WebSearchSpec,WebSearchResult

class Plugin:
    def register(self,ctx):
        ctx.register_web_search(WebSearchSpec(
            "example","Search",self.search,config_fields=(
                {"name":"token","type":"password","required":True},
            ),
        ))

    async def search(self,ctx,request):
        await asyncio.sleep(0)
        if ctx.settings.pop("token")!=ctx.workspace_id:
            raise ValueError("mismatched")
        if request.query=="fail":
            raise RuntimeError("private exception")
        return [WebSearchResult(ctx.workspace_id,str(i)) for i in range(7)]

plugin=Plugin()
""",
    )
    async with PluginTestHost(tmp_path / "host") as host:
        await host.install(source)
        for name in ("alpha", "beta"):
            workspace = await host._workspace(name)
            store = AsyncCredentialStore(
                workspace.workspace_dir / "credentials.yaml",
            )
            await plugin_settings(
                store,
                bind("example", "test-search"),
                changes=dict(
                    values={},
                    secret_changes={"token": name},
                ),
            )

            def select(profile):
                profile.tools.builtin_tools["web_search"].config = dict(
                    provider="example",
                    provider_plugin_id="test-search",
                )

            await update_agent_config_async(name, select)

        observed = set()

        async def run(*, workspace, agent):
            name = workspace.agent_id
            result = await web_search("query")
            assert result.content[0].text == "\n\n".join(
                f"[{i + 1}] {name}\n    URL: {i}" for i in range(5)
            )
            assert (await web_search("fail")).content[0].text == (
                "web_search failed: Plugin search failed"
            )

            observed.add(name)
            return ""

        monkeypatch.setattr(
            task,
            "_initialize_single_proactive_agent",
            AsyncMock(),
        )
        monkeypatch.setattr(task, "build_proactive_memory_context", run)
        monkeypatch.setattr(
            task,
            "_was_interrupted",
            AsyncMock(return_value=True),
        )
        await asyncio.gather(
            task.generate_proactive_response(await host._workspace("alpha")),
            task.generate_proactive_response(await host._workspace("beta")),
        )
        assert observed == {"alpha", "beta"}


async def test_multi_backend_and_owner_replacement(tmp_path):
    from qwenpaw.agents.tools.websearch.factory import bind
    from qwenpaw.plugins.errors import StaleContextError

    source = _search_source(tmp_path)
    manifest = source / "plugin.json"
    data = json.loads(manifest.read_text())
    data["meta"]["web_search"] = [
        {"id": "example", "label": "Translated"},
        {"id": "other"},
    ]
    manifest.write_text(json.dumps(data))
    (source / "plugin.py").write_text(
        """
from qwenpaw.plugins.web_search import WebSearchSpec

class Plugin:
    def register(self,ctx):
        for key in ("example","other"):
            ctx.register_web_search(WebSearchSpec(
                key,"Label",lambda ctx,request:[],
            ))

plugin=Plugin()
""",
    )
    second = shutil.copytree(source, tmp_path / "two")
    data["id"] = "replacement"
    (second / "plugin.json").write_text(json.dumps(data))
    async with PluginTestHost(tmp_path / "host") as host:
        await host.install(source)
        first = bind("example", "test-search")
        assert first and bind("other", "test-search")
        with pytest.raises(RuntimeError):
            await host.install(second)
        assert bind("example", "test-search") is first
        await host.uninstall("test-search")
        await host.install(second, replace=True)
        # The loader retains disabled intent after a failed installation.
        await host.set_enabled("replacement", True)
        assert bind("example", "test-search") is None
        assert bind("example", "replacement")
        with pytest.raises(StaleContextError):
            await first.search(WebSearchRequest("q"), {}, "", "")


@pytest.mark.parametrize(
    "declaration",
    [
        {"name": "", "type": "text"},
        {"name": "token", "type": "password", "default": "invalid"},
        {"name": "x", "type": "unknown"},
        {"name": "x", "type": "number", "min": 2, "max": 1},
        {"name": "x", "type": "select", "options": ["a", "a"]},
        {"name": "x", "type": "boolean", "default": 1},
    ],
)
def test_invalid_fields(declaration):
    from qwenpaw.plugins._web_search import validate_fields
    from qwenpaw.plugins.errors import SDKError

    with pytest.raises(SDKError):
        validate_fields([declaration])


def test_catalogue_distinguishes_missing_failed_and_unreadable(
    tmp_path,
    monkeypatch,
):
    from types import SimpleNamespace

    from qwenpaw.agents.tools.websearch import factory
    from qwenpaw.plugins.architecture import PluginManifest

    monkeypatch.setattr(factory, "get_plugins_dir", lambda: tmp_path)
    monkeypatch.setattr(
        factory,
        "read_config_strict",
        lambda: SimpleNamespace(plugins={}),
    )
    describe = factory.inactive_descriptor
    assert describe("example", "owner", None)["status"] == "missing"
    directory = tmp_path / "owner"
    directory.mkdir()
    manifest = directory / "plugin.json"
    manifest.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):
        describe("example", "owner", None)
    manifest.write_text(
        '{"id":"owner","version":"1.0.0","name":"Search",'
        '"meta":{"web_search":[{"id":"example","label":"Old"}]}}',
        encoding="utf-8",
    )
    failed = describe("example", "owner", None)
    assert failed["status"] == "failed"
    assert failed["label"] == "Old"
    active = SimpleNamespace(
        status="active",
        manifest=PluginManifest(id="owner", version="2.0.0"),
    )
    loader = SimpleNamespace(get_loaded_plugin=lambda owner: active)
    assert describe("example", "owner", loader)["status"] == "unavailable"


async def test_search_errors_stay_on_search_card(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from qwenpaw.agents.tools.websearch import factory
    from qwenpaw.app.routers import tools
    from qwenpaw.config.config import BuiltinToolConfig

    search = BuiltinToolConfig(
        name="web_search",
        config=dict(provider="example", provider_plugin_id="owner"),
    )
    builtin = dict(
        web_search=search,
        read_file=BuiltinToolConfig(name="read_file"),
    )
    profile = SimpleNamespace(tools=SimpleNamespace(builtin_tools=builtin))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    monkeypatch.setattr(
        tools,
        "_search_context",
        AsyncMock(return_value=(None, profile)),
    )
    monkeypatch.setattr(factory, "get_plugins_dir", lambda: tmp_path)

    async def card():
        rows = {row.name: row for row in await tools.list_tools(request)}
        assert rows["read_file"].enabled
        return rows["web_search"]

    other = tmp_path / "other"
    other.mkdir()
    (other / "plugin.json").write_text("{", encoding="utf-8")
    row = await card()
    assert not row.web_search_error
    assert row.web_search_current.status == "missing"
    other.rename(tmp_path / "owner")
    assert (await card()).web_search_error
    search.config = {"provider": False}
    row = await card()
    assert row.web_search_error
    assert row.web_search_current is None
    with pytest.raises(tools.HTTPException) as error:
        await tools.get_tool_config("web_search", request)
    assert error.value.status_code == 503


@pytest.mark.parametrize("provider", ["tavily", "example"])
async def test_repair_invalid_selection(tmp_path, provider):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from qwenpaw.app.routers import tools
    from qwenpaw.agents.tools.websearch import factory
    from qwenpaw.config.config import load_agent_config

    source = _search_source(tmp_path)
    async with PluginTestHost(tmp_path / "host") as host:
        await host.install(source)
        await host._workspace("default")
        load_agent_config("default")
        host._workspace_manager.note_agent_config_changed = Mock()
        host._workspace_manager.reload_agent = AsyncMock(return_value=True)
        request = SimpleNamespace(
            state=SimpleNamespace(agent_id="default"),
            app=SimpleNamespace(
                state=SimpleNamespace(
                    plugin_loader=host._loader,
                    multi_agent_manager=host._workspace_manager,
                ),
            ),
        )

        def invalidate(profile):
            profile.tools.builtin_tools["web_search"].config = {
                "provider": "retired",
            }

        await tools.update_agent_config_async("default", invalidate)
        rows = await tools.list_tools(request)
        card = next(row for row in rows if row.name == "web_search")
        assert card.web_search_error and card.web_search_current is None
        assert any(item.id == provider for item in card.web_search_backends)
        with pytest.raises(ValueError):
            factory.selection(factory.read_profile("default")[0])
        with pytest.raises(tools.HTTPException) as error:
            await tools.get_tool_config("web_search", request)
        assert error.value.status_code == 503
        for bad in ({}, {"provider": " "}, {"provider": "unknown"}):
            with pytest.raises(tools.HTTPException):
                await tools.update_tool_config(
                    "web_search",
                    tools.ToolConfigUpdate(config=bad),
                    request,
                )
        target = dict(provider=provider)
        payload = {}
        if provider == "example":
            target["provider_plugin_id"] = source.name
            payload = dict(values={}, secret_changes={})
        result = await tools.get_tool_config("web_search", request, **target)
        assert result["provider"] == provider
        with pytest.raises(ValueError):
            factory.selection(factory.read_profile("default")[0])
        body = tools.ToolConfigUpdate(config={**target, **payload})
        await tools.update_tool_config("web_search", body, request)
        saved = await tools.get_tool_config("web_search", request)
        assert saved["provider"] == provider
        assert saved.get("provider_plugin_id") == target.get(
            "provider_plugin_id",
        )


@pytest.mark.parametrize("provider", ["tavily", "example"])
async def test_profile_without_tools(tmp_path, provider, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from qwenpaw.app.routers import tools
    from qwenpaw.agents.tools.websearch import factory
    from qwenpaw.config.config import load_agent_config

    source = _search_source(tmp_path)
    async with PluginTestHost(tmp_path / "host") as host:
        await host.install(source)
        workspace = await host._workspace("default")
        path = workspace.workspace_dir / "agent.json"
        path.write_text('{"id":"default","name":"Default"}')
        host._workspace_manager.note_agent_config_changed = Mock()
        host._workspace_manager.reload_agent = AsyncMock(return_value=True)
        request = SimpleNamespace(
            state=SimpleNamespace(agent_id="default"),
            app=SimpleNamespace(
                state=SimpleNamespace(
                    plugin_loader=host._loader,
                    multi_agent_manager=host._workspace_manager,
                ),
            ),
        )

        assert load_agent_config("default").tools is None
        root = factory.read_config_strict()
        inherited = root.tools.builtin_tools
        inherited["web_search"].config = {"provider": "firecrawl"}
        inherited["browser"].enabled = not inherited["browser"].enabled
        monkeypatch.setattr(factory, "read_config_strict", lambda: root)
        profile, _ = factory.read_profile("default")
        assert factory.selection(profile) == ("anysearch", None)
        rows = await tools.list_tools(request)
        card = next(row for row in rows if row.name == "web_search")
        assert card.web_search_current.id == "anysearch"
        initial = await tools.get_tool_config("web_search", request)
        assert initial["provider"] == "anysearch"
        assert load_agent_config("default").tools is None
        target = dict(provider=provider)
        payload = {}
        if provider == "example":
            target["provider_plugin_id"] = source.name
            payload = dict(values={}, secret_changes={})
        body = tools.ToolConfigUpdate(config={**target, **payload})
        await tools.update_tool_config("web_search", body, request)
        saved = await tools.get_tool_config("web_search", request)
        assert saved["provider"] == provider
        assert saved.get("provider_plugin_id") == target.get(
            "provider_plugin_id",
        )
        persisted = load_agent_config("default").tools.builtin_tools
        assert persisted["browser"] == inherited["browser"]
        assert inherited["web_search"].config == {"provider": "firecrawl"}


@pytest.mark.parametrize(
    "extra",
    [{"mcp": {"clients": {"bad": 42}}}, {"running": {"loop": False}}],
)
async def test_optional_config_does_not_hide_tools(tmp_path, extra):
    from types import SimpleNamespace

    from qwenpaw.agents.tools.websearch import factory
    from qwenpaw.app.routers import tools

    async with PluginTestHost(tmp_path / "host") as host:
        workspace = await host._workspace("default")
        path = workspace.workspace_dir / "agent.json"
        search = dict(name="web_search", config={"provider": "tavily"})
        raw = json.dumps(
            dict(
                id="default",
                name="Default",
                tools=dict(builtin_tools={"web_search": search}),
                **extra,
            ),
        )
        path.write_text(raw, encoding="utf-8")
        request = SimpleNamespace(
            state=SimpleNamespace(agent_id="default"),
            app=SimpleNamespace(
                state=SimpleNamespace(
                    plugin_loader=host._loader,
                    multi_agent_manager=host._workspace_manager,
                ),
            ),
        )
        rows = await tools.list_tools(request)
        assert any(row.name == "browser" for row in rows)
        card = next(row for row in rows if row.name == "web_search")
        assert card.web_search_current.id == "tavily"
        profile, _ = factory.read_profile("default")
        assert factory.selection(profile) == ("tavily", None)
        assert path.read_text(encoding="utf-8") == raw


async def test_clear_optional_numbers(tmp_path):
    from types import SimpleNamespace
    from qwenpaw.agents.tools.websearch.credentials import (
        InvalidSettings,
        plugin_settings,
    )
    from qwenpaw.drivers.credentials.store import AsyncCredentialStore

    fields = (
        dict(name="limit", type="number", default=5),
        dict(name="offset", type="number"),
        dict(name="count", type="number", required=True),
        dict(name="language", type="text"),
    )
    adapter = SimpleNamespace(
        spec=SimpleNamespace(id="example", config_fields=fields),
        plugin_id="owner",
        active=True,
    )
    store = AsyncCredentialStore(tmp_path / "credentials.yaml")

    async def save(**values):
        return await plugin_settings(
            store,
            adapter,
            changes=dict(values=values, secret_changes={}),
        )

    await save(limit=8, offset=1, count=2)
    for invalid in (dict(count=None), dict(language=None), dict(limit="")):
        with pytest.raises(InvalidSettings):
            await save(**invalid)
    assert (await plugin_settings(store, adapter))["limit"] == 8
    await save(limit=None, offset=None, language="zh")
    record = await store.get("tool/web_search/plugins/owner/example")
    assert record.public == {"language": "zh", "count": 2}
    expected = {**record.public, "limit": 5}
    assert await plugin_settings(store, adapter) == expected
    assert (await plugin_settings(store, adapter, form=True))[
        "values"
    ] == expected
    assert (await save(limit=0))["limit"] == 0


@pytest.mark.parametrize("bad", ["null", "true", "[1]", "{x: 2}"])
async def test_invalid_optional_plugin_secret(tmp_path, bad, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from qwenpaw.agents.tools.websearch.credentials import (
        InvalidSettings,
        plugin_settings,
    )
    from qwenpaw.agents.tools.websearch.plugin import PluginSearchProvider
    from qwenpaw.drivers.credentials.store import AsyncCredentialStore
    from qwenpaw.security import secret_store

    monkeypatch.setenv("QWENPAW_DISABLE_KEYRING", "1")
    monkeypatch.setattr(secret_store, "_get_secret_dir", lambda: tmp_path)
    monkeypatch.setattr(secret_store, "_cached_master_key", None)
    spec = SimpleNamespace(
        id="demo",
        config_fields=(dict(name="token", type="password"),),
    )
    adapter = SimpleNamespace(
        active=True,
        plugin_id="owner",
        spec=spec,
        search=AsyncMock(),
    )
    path = tmp_path / "credentials.yaml"
    provider = PluginSearchProvider(adapter, "default", tmp_path)
    path.mkdir()
    with pytest.raises(InvalidSettings):
        await provider.search("test")
    path.rmdir()
    path.write_text("~\n", encoding="utf-8")
    with pytest.raises(InvalidSettings):
        await provider.search("test")
    path.write_text(
        "version: 1\ncredentials:\n  tool/web_search/plugins/owner/demo:\n"
        f"    kind: static\n    secrets:\n      token: {bad}\n",
        encoding="utf-8",
    )
    with pytest.raises(InvalidSettings):
        await provider.search("test")
    adapter.search.assert_not_awaited()
    store = AsyncCredentialStore(path)
    form = await plugin_settings(store, adapter, form=True)
    assert form["reset_fields"] == ["token"]
    assert form["configured_secrets"] == []
    assert form["values"] == {}
    await plugin_settings(
        store,
        adapter,
        changes=dict(values={}, secret_changes={"token": "replacement"}),
    )
    assert await plugin_settings(store, adapter) == {"token": "replacement"}
