# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for QwenPaw Desktop (Tauri sidecar).

Shared spec for both macOS and Windows. Builds an onedir backend bundle so the
desktop startup can load Python directly without onefile extraction. The same
bundle also includes a qwenpaw CLI executable for the Windows installer PATH
option.
"""

import os
import runpy
import shutil
import sys
import tomllib
from importlib.metadata import packages_distributions
from pathlib import Path

from PyInstaller.building.utils import format_binaries_and_datas
from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

REPO_ROOT = Path(SPECPATH).parent.parent

SRC = REPO_ROOT / "src" / "qwenpaw"
MAIL_MCP_SRC = REPO_ROOT / "packages" / "qwenpawmail-mcp" / "src"
_external_channel_modules = tuple(
    "qwenpaw.app.channels." + row["channel_key"]
    for row in runpy.run_path(
        str(SRC / "plugins/official_channel_catalog.py")
    )["OFFICIAL_CHANNELS"]
)


def core_channel_module(name):
    return not any(
        name == module or name.startswith(module + ".")
        for module in _external_channel_modules
    )


if sys.platform == "darwin":
    codesign_identity = os.environ.get(
        "PYINSTALLER_CODESIGN_IDENTITY"
    ) or os.environ.get("APPLE_SIGNING_IDENTITY")
    if not codesign_identity:
        codesign_identity = None
else:
    codesign_identity = None


def collect_tree(source_dir, target_dir):
    return [
        (
            str(path),
            str(Path(target_dir) / path.relative_to(source_dir).parent),
        )
        for path in source_dir.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]


# Match the legacy desktop package: the FastAPI backend serves the web console
# from qwenpaw/console, so Tauri can navigate to the backend-hosted same-origin
# console after the sidecar is ready.
CONSOLE_DIST = REPO_ROOT / "console" / "dist"
if not (CONSOLE_DIST / "index.html").is_file():
    raise SystemExit(
        f"console dist not found at {CONSOLE_DIST}; "
        "run npm run build:prod in console/ before PyInstaller"
    )

_data_dirs = [
    ("agents/skills", "qwenpaw/agents/skills"),
    ("agents/md_files", "qwenpaw/agents/md_files"),
    (
        "agents/context/visual_compression/assets",
        "qwenpaw/agents/context/visual_compression/assets",
    ),
    ("tokenizer", "qwenpaw/tokenizer"),
    ("security/tool_guard/rules", "qwenpaw/security/tool_guard/rules"),
    ("security/skill_scanner/rules", "qwenpaw/security/skill_scanner/rules"),
    ("security/skill_scanner/data", "qwenpaw/security/skill_scanner/data"),
    ("providers/data", "qwenpaw/providers/data"),
]
datas = [
    (str(SRC / src), dst) for src, dst in _data_dirs if (SRC / src).is_dir()
]
datas.append((str(REPO_ROOT / "plugins/hub"), "qwenpaw/plugins/bundled/hub"))
# Keep the offline, opt-in MCP payload identical to wheel package data. Do not
# copy the whole author tree (which may contain node_modules or build caches).
_packaging = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())[
    "tool"
]["setuptools"]
for _name in ("mcp", "codex"):
    _optional_package = f"qwenpaw.plugins.bundled.optional.{_name}"
    _optional_source = REPO_ROOT / _packaging["package-dir"][_optional_package]
    for _pattern in _packaging["package-data"][_optional_package]:
        for _path in sorted(_optional_source.glob(_pattern)):
            if _path.is_file():
                datas.append(
                    (
                        str(_path),
                        str(
                            Path(*_optional_package.split("."))
                            / _path.relative_to(_optional_source).parent
                        ),
                    ),
                )
datas.append(
    (
        str(REPO_ROOT / "plugins/provider"),
        "qwenpaw/plugins/bundled/provider",
    )
)
datas += collect_tree(CONSOLE_DIST, "qwenpaw/console")
# Ship the SDK adapter as source data, without analysing its optional imports.
datas += collect_tree(
    REPO_ROOT / "plugins/transcription/local-whisper",
    "qwenpaw/plugins/bundled/transcription/local-whisper",
)
datas.append(
    (
        str(SRC / "browser/control_link/injected/engine.js"),
        "qwenpaw/browser/control_link/injected",
    ),
)

# Include ReMe package data files (configs, tool yamls, plugin manifests, etc.).
# The plugin packages are discovered through importlib.metadata entry points,
# so PyInstaller cannot infer either their modules or their data files from
# QwenPaw's static imports.
datas += collect_data_files("reme")
datas += collect_data_files("reme_auto_fin")
datas += collect_data_files("reme_daily_paper")
datas += collect_data_files("agentscope")
datas += collect_data_files(
    "agentscope.tool._builtin._scripts",
    include_py_files=True,
)
datas += collect_data_files(
    "agentscope.workspace._mcp_gateway",
    include_py_files=True,
)

# Standalone workers need readable sources outside the frozen module archive.
for relative in (
    "modes/coding/_worker.py",
    "agents/context/scroll/memoryspace.py",
    "backup/_ops/sqlite_snapshot.py",
    "utils/sqlite_uri.py",
):
    datas.append(
        (str(SRC / relative), str(Path("qwenpaw") / Path(relative).parent)),
    )

# The dependency gate needs complete host metadata, not only the packages
# that query their own versions. Both desktop builds install qwenpaw[full].
# Optional Harness runtimes remain outside that dependency graph.
datas += runpy.run_path(str(Path(SPECPATH) / "collect_runtime_metadata.py"))[
    "collect_runtime_metadata"
](
    ["qwenpaw[full]"],
    copy_metadata,
)

# Preserve metadata for historical optional integrations when installed.
_metadata_pkgs = [
    "qwenpaw",
    "fastmcp",
    "mcp",
    "httpx",
    "httpcore",
    "anyio",
    "sniffio",
    "starlette",
    "pydantic",
    "pydantic-core",
    "pydantic-settings",
    "uvicorn",
    "openai",
    "anthropic",
    "tiktoken",
    "agentscope",
    "agentscope-runtime",
    "reme-ai",
    "reme-auto-fin",
    "reme-daily-paper",
    "huggingface_hub",
]
for _pkg in _metadata_pkgs:
    try:
        datas += copy_metadata(_pkg, recursive=True)
    except Exception:
        pass

BACKEND_ENTRY = SRC / "tauri" / "entry.py"
CLI_ENTRY = SRC / "tauri" / "cli_entry.py"
ENTRY_SCRIPTS = (BACKEND_ENTRY, CLI_ENTRY)

a = Analysis(
    [str(path) for path in ENTRY_SCRIPTS],
    pathex=[str(REPO_ROOT), str(REPO_ROOT / "src"), str(MAIL_MCP_SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        # Optional PyTorch imports this stdlib module after installation.
        "pickletools",
        # Bundled Hub entrypoints are plugin data, not statically imported.
        "qwenpaw.market.providers.qwenpaw",
        "qwenpaw.market.providers.clawhub",
        "qwenpaw.market.providers.modelscope",
        "qwenpaw.market.providers.aliyun",
        # uvicorn internals (not auto-discovered by PyInstaller)
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        # All CLI sub-commands (dynamically loaded by Click)
        *collect_submodules("qwenpaw.cli"),
        # The mail MCP package lives under a second setuptools source root.
        *collect_submodules("qwenpawmail_mcp"),
        # External runtimes live in the authenticated readable ZIP resources.
        # Keep common host/QR services and Console in the frozen host.
        *collect_submodules(
            "qwenpaw.app.channels", filter=core_channel_module
        ),
        # Console channel — required by qwenpaw.app.channels.registry but
        # loaded via importlib.import_module(".console", ...), so PyInstaller
        # cannot discover it. Without this entry the desktop bundle fails to
        # start with ModuleNotFoundError on qwenpaw.app.channels.console.channel.
        "qwenpaw.app.channels.console",
        # ACP runner support is lazily imported by delegate_external_agent.
        *collect_submodules("qwenpaw.agents.acp"),
        # PawApp SDK modules are imported by installed app plugins at runtime.
        *collect_submodules("qwenpaw.pawapp"),
        # ASGI app entry points
        "qwenpaw.app._app",
        "qwenpaw.app.multi_agent_manager",
        "qwenpaw.app.chats",
        "qwenpaw.app.task_tracker",
        "qwenpaw.runtime.commands",
        # Backup modules are exposed through qwenpaw.backup.__getattr__, which
        # PyInstaller cannot discover from static imports.
        *collect_submodules("qwenpaw.backup"),
        # ReMe loads these plugin backends from plugin.yaml targets exposed by
        # distribution entry points, which are invisible to static analysis.
        *collect_submodules("reme_auto_fin"),
        *collect_submodules("reme_daily_paper"),
        # Third-party packages that use dynamic imports. Use
        # collect_submodules() for packages that load many submodules by name;
        # keep the bare package string when runtime code imports only the
        # package root or when PyInstaller needs the top-level module anchor.
        *collect_submodules("dotenv"),
        "dotenv",
        *collect_submodules("acp"),
        "acp",
        "psutil",
        "multipart",
        "websockets",
        # Model download SDKs reuse the host's tqdm at runtime. Their
        # imports are outside PyInstaller's analysis of the host.
        "tqdm.auto",
        *collect_submodules("agentscope.tool._builtin._scripts"),
        *collect_submodules("agentscope.workspace._mcp_gateway"),
        *collect_submodules("chromadb"),
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Keep optional audio, Harness and external Channel modules out of the backend.
    excludes=[
        "whisper",
        "torch",
        "torchaudio",
        "torchvision",
        "triton",
        "qwenpaw.harnesses",
        "openai_codex",
        "codex_cli_bin",
        "qoder_agent_sdk",
        "modelscope",
        "lark_oapi",
        "dingtalk_stream",
        "alibabacloud_dingtalk",
        # The desktop bundle does not need GPU/CUDA wheels; the Linux build
        # installs CPU-only torch, which is what this exclusion keeps out.
        "nvidia",
        "triton",
        *_external_channel_modules,
    ],
    noarchive=False,
)

# Runtime plugin installs must see the versions of all bundled host packages,
# including packages that never query their own metadata. Only collect metadata
# for modules actually included by Analysis, not unused build-environment tools.
_distributions = packages_distributions()
_bundled_roots = {
    name.replace("/", ".").split(".", 1)[0]
    for name, *_ in [*a.pure, *a.binaries]
}
_bundled_packages = {
    package
    for root in _bundled_roots
    for package in _distributions.get(root, ())
}
for _pkg in sorted(_bundled_packages):
    a.datas += [
        (destination, source, "DATA")
        for destination, source in format_binaries_and_datas(
            copy_metadata(_pkg)
        )
    ]

pyz = PYZ(a.pure)


def executable_scripts(scripts, selected_entry, entry_scripts):
    """Keep every non-entry Analysis script plus one application entry."""
    selected_path = Path(selected_entry).resolve()
    entry_paths = {Path(path).resolve() for path in entry_scripts}
    if selected_path not in entry_paths:
        raise SystemExit(f"unknown script entry: {selected_entry}")

    selected_scripts = []
    selected_entry_count = 0
    for item in scripts:
        source_path = Path(item[1]).resolve()
        if source_path in entry_paths:
            if source_path == selected_path:
                selected_scripts.append(item)
                selected_entry_count += 1
            continue
        selected_scripts.append(item)

    if selected_entry_count != 1:
        raise SystemExit(
            "script entry must appear exactly once: "
            f"{selected_entry} (found {selected_entry_count})"
        )
    return selected_scripts


backend_scripts = executable_scripts(a.scripts, BACKEND_ENTRY, ENTRY_SCRIPTS)
cli_scripts = executable_scripts(a.scripts, CLI_ENTRY, ENTRY_SCRIPTS)


backend_exe = EXE(
    pyz,
    backend_scripts,
    [],
    name="qwenpaw-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX triggers antivirus false positives and can corrupt binaries.
    upx=False,
    console=False,
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=codesign_identity,
    exclude_binaries=True,
)

cli_exe = EXE(
    pyz,
    cli_scripts,
    [],
    name="qwenpaw",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=codesign_identity,
    exclude_binaries=True,
)

coll = COLLECT(
    backend_exe,
    cli_exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="qwenpaw-backend",
)


def _strip_cuda_payload(bundle):
    """Drop the CUDA runtime that torch pulls in through the whisper extra.

    The ``nvidia-*`` wheels and ``triton`` add several gigabytes and are only
    usable with a matching driver. Desktop installs fetch llama.cpp on demand
    for local inference, so only torch's CPU path is shipped. PyInstaller
    collects these libs from package data rather than from imports, so the
    ``excludes`` entry alone is not enough.
    """
    for entry in sorted((bundle / "_internal").glob("*")):
        # Match the payload only. ``triton-*.dist-info`` must stay: Whisper
        # declares triton, and plugin dependency checks read that metadata.
        name = entry.name
        if name not in ("nvidia", "triton") and not name.startswith(
            ("nvidia.", "triton."),
        ):
            continue
        print(f"stripping CUDA payload: {name}")
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()


_strip_cuda_payload(Path(DISTPATH) / "qwenpaw-backend")
