# -*- coding: utf-8 -*-
"""URL path handling for the real file preview ASGI route."""

from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from qwenpaw.app.routers import files


@pytest.mark.parametrize(
    "directory",
    ["media#1", "media?1", "media%201", "media 1", "media"],
)
async def test_preview_decodes_encoded_filesystem_path_once(
    tmp_path,
    monkeypatch,
    directory,
):
    workspace = tmp_path / "workspace"
    target = workspace / directory / "note.txt"
    target.parent.mkdir(parents=True)
    target.write_bytes(f"content for {directory}".encode())

    monkeypatch.setattr(files, "_ALLOWED_ROOT", workspace)
    monkeypatch.setattr(
        files,
        "_is_preview_outside_workspace_allowed",
        lambda: False,
    )
    app = FastAPI()
    app.include_router(files.router, prefix="/api")
    request_path = f"/api/files/preview{quote(str(target), safe='/')}"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(request_path)
        head = await client.head(request_path)

    assert response.status_code == 200
    assert response.content == f"content for {directory}".encode()
    assert head.status_code == 200
