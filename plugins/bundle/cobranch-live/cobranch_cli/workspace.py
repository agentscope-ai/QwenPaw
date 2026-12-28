# -*- coding: utf-8 -*-
"""Keep a QwenPaw workspace on the same CLI profile across chats."""

import json
import os
from pathlib import Path

from .heartbeat import locked, write_atomic


def qwenpaw_root():
    return (
        Path(os.environ.get("QWENPAW_WORKING_DIR") or Path.home() / ".qwenpaw")
        .expanduser()
        .resolve()
    )


def workspace_profile(workspace, requested, *, register):
    if (
        not workspace
        or Path(workspace).name != workspace
        or workspace in {".", ".."}
    ):
        raise ValueError("Invalid QwenPaw workspace ID.")
    directory = qwenpaw_root() / "cobranch-profiles" / workspace
    record = directory / "profile.json"
    if register:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with locked(directory / "profile.lock"):
            if not record.exists():
                profile = (
                    (requested or directory / "cli").expanduser().resolve()
                )
                write_atomic(record, json.dumps(str(profile)))
    if record.exists():
        return Path(json.loads(record.read_text(encoding="ascii")))
    return requested or directory / "cli"


def workspace_at(root, cwd):
    owners = {}
    try:
        config = json.loads((root / "config.json").read_text(encoding="utf-8"))
        profiles = config.get("agents", {}).get("profiles")
        if profiles is not None:
            legacy_root = Path.home() / ".copaw"
            for agent_id, profile in profiles.items():
                raw = profile["workspace_dir"]
                if not isinstance(raw, str) or not raw.strip():
                    raise ValueError("Invalid workspace_dir")
                path = Path(raw).expanduser()
                # QwenPaw rebases old ~/.copaw paths onto its active data root.
                if path.is_relative_to(legacy_root):
                    path = path.relative_to(legacy_root)
                directory = (root / path).resolve()
                owners.setdefault(directory, []).append(agent_id)
    except FileNotFoundError:
        profiles = None
    except (
        OSError,
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
        RuntimeError,
    ) as error:
        if os.environ.get("QWENPAW_WORKING_DIR") or cwd.is_relative_to(root):
            raise ValueError(
                "无法读取 QwenPaw 的工作区登记信息，请检查 config.json。",
            ) from error
        return None
    if profiles is not None:
        for directory in (cwd, *cwd.parents):
            matches = owners.get(directory, [])
            if len(matches) > 1:
                raise ValueError("多个 QwenPaw Agent 登记了同一工作区，请为它们设置不同的目录。")
            if matches:
                return matches[0]
        return None

    # Older installations may have only the default layout and agent.json.
    workspaces = root / "workspaces"
    parts = (
        cwd.relative_to(workspaces).parts
        if cwd.is_relative_to(workspaces)
        else ()
    )
    if parts and (workspaces / parts[0] / "agent.json").is_file():
        return parts[0]
    return None


def cli_profile(*, register=False):
    configured = os.environ.get("COBRANCH_CONFIG_DIR")
    requested = Path(configured).expanduser() if configured else None
    workspace = workspace_at(qwenpaw_root(), Path.cwd().resolve())
    if workspace is not None:
        return workspace_profile(workspace, requested, register=register)
    if os.environ.get("QWENPAW_WORKING_DIR"):
        raise ValueError(
            "请在当前 Agent 的 QwenPaw 工作区或其子目录运行 cb，以便确认该 Agent 的课题绑定。",
        )
    return requested or Path.home() / ".cobranch"
