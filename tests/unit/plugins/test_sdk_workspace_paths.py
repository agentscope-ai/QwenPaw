# -*- coding: utf-8 -*-
"""Real workspace/chat metadata, filesystem links and stale call ownership."""

from dataclasses import replace
from urllib.parse import quote
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from qwenpaw.app import base_path
from qwenpaw.app.routers import files
from qwenpaw.plugins._identity import bind_request_runtime
from qwenpaw.plugins.context import RequestContext
from qwenpaw.plugins.errors import SDKAccessError, StaleContextError
from qwenpaw.runtime.runtime import Runtime
from qwenpaw.schemas import AgentRequest


@pytest.mark.parametrize("mount", ["/", "/app", "/工作 台/api/"])
async def test_media_preview_uses_active_mount(
    sdk_component,
    monkeypatch,
    mount,
):
    monkeypatch.setattr(base_path, "_server_base_path", None)
    monkeypatch.setenv("QWENPAW_BASE_PATH", mount)
    active = base_path.initialize_server_base_path()
    app = FastAPI()
    app.include_router(files.router, prefix="/api")
    app.add_middleware(base_path.BasePathMiddleware, base_path=active)
    # A saved setting must not change links until the server restarts.
    monkeypatch.setenv("QWENPAW_BASE_PATH", "/next")
    async with sdk_component() as (_, ctx):
        plugin = ctx.media.write("sample.txt", b"plugin")
        async with ctx._invocation(workspace_id="one", session_id="s") as call:
            workspace = await call.media.awrite("docs/a #1.txt", b"workspace")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            for attachment, content in (
                (plugin, b"plugin"),
                (workspace, b"workspace"),
            ):
                response = await client.get(attachment.preview_url)
                assert response.status_code == 200
                assert response.content == content
                assert attachment.url.startswith("file://")
                assert attachment.preview_url.startswith(
                    f"{quote(mount.rstrip('/'))}/api/files/preview/",
                )
        assert workspace.preview_url.endswith("/docs/a%20%231.txt")


@pytest.mark.parametrize(
    ("old", "new"),
    [("", "/app"), ("/old", "/工作 台/api"), ("/app", ""), ("/app", "/app")],
)
async def test_history_preview_follows_server_restart(
    sdk_component,
    monkeypatch,
    old,
    new,
):
    from agentscope.message import Base64Source, Msg
    from qwenpaw.plugins._messages import from_host, to_host
    from qwenpaw.plugins.messages import ContentBlock, Message

    monkeypatch.setattr(base_path, "_server_base_path", old)
    async with sdk_component() as (_, ctx):
        attachment = ctx.media.write("api/files/preview/图 #1.txt", b"history")
        file = ContentBlock("file", attachment=attachment)
        image = ctx.media.write("image.png", b"image", mime_type="image/png")
        result = ContentBlock(
            "tool_result",
            id="result",
            name="generate",
            output=(ContentBlock("image", attachment=image),),
        )
        host = to_host(Message("assistant", (file, result)))
        # The host can replace the image source with inline data before saving.
        host.content[1].output[0].source = Base64Source(
            media_type="image/png",
            data="aW1hZ2U=",
        )
        saved = host.model_dump_json()
        monkeypatch.setenv("QWENPAW_BASE_PATH", new or "/")
        before = from_host(Msg.model_validate_json(saved))
        assert before.content[0].attachment == attachment
        active = base_path.initialize_server_base_path()
        restored = from_host(Msg.model_validate_json(saved))
        assert restored.content[0].attachment.url == attachment.url
        inline = restored.content[1].output[0].attachment
        assert inline.url == "data:image/png;base64,aW1hZ2U="

        app = FastAPI()
        app.include_router(files.router, prefix="/api")
        app.add_middleware(base_path.BasePathMiddleware, base_path=active)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            for original, current, expected in (
                (attachment, restored.content[0].attachment, b"history"),
                (image, inline, b"image"),
            ):
                assert (
                    current.preview_url
                    == quote(new) + original.preview_url[len(old) :]
                )
                response = await client.get(current.preview_url)
                assert response.status_code == 200
                assert response.content == expected


def test_history_with_legacy_unescaped_media_root(tmp_path, monkeypatch):
    from agentscope.message import Msg
    from qwenpaw import constant
    from qwenpaw.plugins._messages import from_host, to_host
    from qwenpaw.plugins.messages import ContentBlock, Message
    from qwenpaw.plugins.storage import MediaStore, PluginStorage

    media = tmp_path / "媒体 files"
    monkeypatch.setattr(constant, "DEFAULT_MEDIA_DIR", media)
    root = media / "plugins" / "demo"
    storage = PluginStorage(root, lambda: None)
    legacy = MediaStore(storage, f"/api/files/preview/{root}")
    block = ContentBlock("file", attachment=legacy.write("a #1.txt", b"old"))
    saved = to_host(Message("assistant", (block,))).model_dump_json()
    monkeypatch.setattr(base_path, "_server_base_path", "/app")
    restored = from_host(Msg.model_validate_json(saved)).content[0].attachment
    assert restored.url == block.attachment.url
    assert restored.preview_url == (
        f"/app/api/files/preview/{quote(root.as_posix(), safe='/:')}/a%20%231.txt"
    )


async def test_custom_history_previews_are_preserved(
    sdk_component,
    monkeypatch,
):
    from agentscope.message import Msg
    from qwenpaw.plugins._messages import from_host, to_host
    from qwenpaw.plugins.messages import ContentBlock, Message

    monkeypatch.setattr(base_path, "_server_base_path", "/old")
    async with sdk_component() as (_, ctx):
        local = ctx.media.write("local.txt", b"local")
        original = local.preview_url
        attachments = (
            replace(local, preview_url="https://example.test" + original),
            replace(local, preview_url="//example.test" + original),
            replace(local, preview_url=original + "?size=small"),
            replace(local, preview_url=original + "#page=2"),
            replace(local, preview_url="/old/api/files/preview/custom"),
            replace(local, preview_url=original + ".thumbnail"),
            replace(local, url="https://example.test/remote.txt"),
        )
        blocks = tuple(ContentBlock("file", attachment=a) for a in attachments)
        saved = to_host(Message("assistant", blocks)).model_dump_json()
        monkeypatch.setattr(base_path, "_server_base_path", "/new")
        restored = from_host(Msg.model_validate_json(saved))
        assert (
            tuple(block.attachment for block in restored.content)
            == attachments
        )


async def test_workspace_paths_follow_exact_session_owner_and_reject_escapes(
    sdk_component,
    tmp_path,
):
    alice, bob, extra, outside = (
        tmp_path / name for name in ("alice", "bob", "extra", "outside")
    )
    for path in (alice, bob, extra, outside):
        path.mkdir()
    (alice / "escape").symlink_to(outside, target_is_directory=True)
    (alice / "allowed").symlink_to(extra, target_is_directory=True)
    async with sdk_component() as (host, ctx):
        workspace = await host._workspace("one")
        other = await host._workspace("two")
        for user, paths in (("alice", (alice, extra)), ("bob", (bob,))):
            chat = await workspace.chat_manager.get_or_create_chat(
                session_id="shared",
                user_id=user,
                channel="console",
            )
            await workspace.chat_manager.set_session_project_dirs(
                chat.id,
                [{"path": str(path)} for path in paths],
            )

        async with ctx._invocation(
            workspace_id="one",
            session_id="shared",
            identity=RequestContext("one", "shared", "console", "alice"),
        ) as call:
            service = call.workspace_ops
            assert service.directory == workspace.workspace_dir.resolve()
            assert await service.project_directories() == (alice, extra)
            assert await service.resolve_path("new.txt") == alice / "new.txt"
            assert (
                await service.resolve_path("allowed/new.txt")
                == extra / "new.txt"
            )
            for path in (
                "escape/secret",
                "../../escape",
                other.workspace_dir / "secret",
                outside,
            ):
                with pytest.raises(SDKAccessError):
                    await service.resolve_path(path)
            bob_call = replace(
                call,
                identity=RequestContext("one", "shared", "console", "bob"),
            )
            assert await bob_call.workspace_ops.project_directories() == (bob,)
            foreign = replace(
                call,
                identity=RequestContext("one", "shared", "email", "alice"),
            )
            assert await foreign.workspace_ops.project_directories() == ()

        with pytest.raises(StaleContextError):
            await service.resolve_path("late")


async def test_pinned_turn_projects_and_other_workspace_do_not_mix(
    sdk_component,
    tmp_path,
):
    from qwenpaw.config.context import (
        current_project_dirs,
        current_session_id,
        current_workspace_dir,
    )
    from qwenpaw.services.project_directory import (
        resolve_effective_project_dirs,
    )
    from qwenpaw.app.agent_context import _current_user_id, _current_channel

    async with sdk_component() as (host, ctx):
        one = await host._workspace("one")
        two = await host._workspace("two")
        project = tmp_path / "pinned"
        project.mkdir()
        pinned = resolve_effective_project_dirs(
            one.workspace_dir,
            request_override=str(project),
        ).dirs
        tokens = (
            (_current_user_id, _current_user_id.set("alice")),
            (_current_channel, _current_channel.set("console")),
            (current_project_dirs, current_project_dirs.set(pinned)),
            (current_session_id, current_session_id.set("same")),
            (
                current_workspace_dir,
                current_workspace_dir.set(one.workspace_dir),
            ),
        )
        try:
            for wid, root, expected in (
                ("one", one.workspace_dir, (project,)),
                ("two", two.workspace_dir, ()),
            ):
                async with ctx._invocation(
                    workspace_id=wid,
                    session_id="same",
                    identity=RequestContext(wid, "same", "console", "alice"),
                ) as call:
                    assert (
                        await call.workspace_ops.project_directories()
                        == expected
                    )
                    assert (
                        await call.workspace_ops.resolve_path("file")
                        == (project if expected else root) / "file"
                    )
                    other_user = replace(
                        call,
                        identity=RequestContext(wid, "same", "console", "bob"),
                    )
                    assert (
                        await other_user.workspace_ops.project_directories()
                        == ()
                    )
        finally:
            for variable, token in reversed(tokens):
                variable.reset(token)

        isolated = tmp_path / "isolated"
        isolated.mkdir()
        owner = SimpleNamespace(agent_id="one", workspace_dir=isolated)
        request = AgentRequest(session_id="same", user_id="alice")
        runtime = Runtime(workspace=owner, app_services=None)
        turn = runtime._build_context(request)
        turn.project_directories = resolve_effective_project_dirs(
            isolated,
            request_override=str(project),
        )
        identity = RequestContext("one", "same", "", "alice")
        with bind_request_runtime(turn):
            async with ctx._invocation(
                workspace_id="one",
                session_id="same",
                identity=identity,
            ) as call:
                assert call.workspace_ops.directory == isolated.resolve()
                assert await call.workspace_ops.project_directories() == (
                    project.resolve(),
                )
                assert await call.workspace_ops.resolve_path("file") == (
                    project.resolve() / "file"
                )
