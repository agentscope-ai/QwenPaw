# -*- coding: utf-8 -*-
"""Browser screenshot placement and path contract."""
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwenpaw.browser.control_link import cdp_verbs
from qwenpaw.config import context
from qwenpaw.config.config import BrowserConfig


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["unset", "relative", "absolute", "no_ctx"])
async def test_screenshot_directory(tmp_path, monkeypatch, mode):
    workspace = tmp_path / "workspace"
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(
        context,
        "current_workspace_dir",
        ContextVar(
            "workspace", default=None if mode == "no_ctx" else workspace
        ),
    )
    monkeypatch.setattr(
        context,
        "current_project_dir",
        ContextVar("project", default=project),
    )
    monkeypatch.setattr(cdp_verbs, "WORKING_DIR", tmp_path)
    absolute = tmp_path / "other" / "shots"
    settings = {
        "unset": {},
        "relative": {"screenshot_dir": ".cache/shots"},
        "no_ctx": {"screenshot_dir": ".cache/shots"},
        "absolute": {"screenshot_dir": str(absolute)},
    }[mode]
    config = SimpleNamespace(browser=BrowserConfig.model_validate(settings))
    monkeypatch.setattr(cdp_verbs, "load_config", lambda: config)
    directory = {
        "unset": project,
        "relative": workspace / ".cache/shots",
        "no_ctx": tmp_path / "workspaces/default/.cache/shots",
        "absolute": absolute,
    }[mode]

    image = b"browser capture"
    result = await cdp_verbs.persist_screenshot_async(image)
    path = Path(result["path"])
    assert path.is_absolute() and path.parent == directory
    assert path.read_bytes() == image
    assert await cdp_verbs.persist_screenshot_async(image) == result
    if mode != "unset":
        assert list(project.iterdir()) == []
