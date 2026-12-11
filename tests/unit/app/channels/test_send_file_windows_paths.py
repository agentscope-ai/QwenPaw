# -*- coding: utf-8 -*-
"""End-to-end and unit tests for Issue #9100 Windows verbatim media paths.

Covers:
- Legacy ``\\\\?\\`` workspace/media configs through ``send_file_to_user`` ->
  ``URLSource`` -> ``IsolatedChannelProxy`` -> QQ ``c2c`` upload body.
- Outbound ``pending`` pin lifecycle across confirmed success, definite
  failure without side effects, and unknown IPC outcomes.
- Real 265+ char Windows long workspaces (QQ auth + SQLite chat storage)
  and simulated ``LongPathsEnabled=0`` (long root and deep file under short
  root).
- Unambiguous ``report%20.png`` vs ``report .png`` round-trip across
  ``send_file_to_user``, ``_compat/message.py``, ``message_processing.py``,
  and full ``formatter.format()`` with real ``tool_result.output`` history.
- Legacy persisted ``file:///?/C:/...`` history recovery vs deleted files.
- Single-path binding per ``tool_call.id`` (TOCTOU, consecutive identical
  inputs across child tasks, approval resume, ``run_tool_batch``, and
  governance/guardian parity).
"""

from __future__ import annotations

import asyncio
import base64
import gc
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from PIL import Image

from agentscope.agent import Agent
from agentscope.event import ConfirmResult, UserConfirmResultEvent
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import (
    DataBlock,
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolCallState,
    ToolResultBlock,
    ToolResultState,
    URLSource,
)
from agentscope.permission import (
    PermissionBehavior,
    PermissionContext,
    PermissionDecision,
    PermissionEngine,
    PermissionMode,
    PermissionRule,
)
from agentscope.state import AgentState
from agentscope.tool import FunctionTool, ToolChunk, Toolkit
import pytest

from qwenpaw._compat.message import _ensure_url_scheme, msg_from_dict
from qwenpaw.agents import model_factory as mf
from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.agents.tools import send_file
from qwenpaw.agents.tools.file_io import _path_to_file_url
from qwenpaw.agents.tools.run_tool_batch import (
    _call_tool as run_batch_call_tool,
    run_tool_batch,
)
from qwenpaw.agents.tools.send_file import send_file_to_user
from qwenpaw.agents.utils import message_processing as mp
from qwenpaw.agents.utils.image_freezing import freeze_local_images_async
from qwenpaw.app.channels import manager as channel_manager_mod
from qwenpaw.app.channels import registry as channel_registry_mod
from qwenpaw.app.channels.isolated_proxy import (
    ChannelDeliveryError,
    IsolatedChannelProxy,
)
from qwenpaw.app.channels.manager import _ChannelStartContext
from qwenpaw.app.channels.process_supervisor import (
    ChannelCallUnknown,
    LaunchSpec,
)
from qwenpaw.app.channels.renderer import (
    ChannelDisplayConfig,
    blocks_to_semantic_parts,
)
from qwenpaw.app.channels.utils import (
    file_url_to_local_path,
    is_path_within_roots,
)
from qwenpaw.app.chats.event_store import ConversationEventStore
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo.json_repo import JsonChatRepository
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.utils import _abspath_from_url, _is_local_file_url
from qwenpaw.channel_protocol.descriptor import Entrypoint
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.config.context import (
    current_agent_state,
    current_project_dir,
    current_project_dirs,
    current_toolkit,
    current_workspace_dir,
)
from qwenpaw.config.utils import _normalize_working_dir_bound_paths
from qwenpaw.constant import _normalize_resolved_path
from qwenpaw.governance.policy import (
    GovernanceAction,
    GovernancePolicy,
    GovernanceRule,
)
from qwenpaw.governance.resource_governor import ResourceGovernor
from qwenpaw.governance.tool_adapter import PolicyGuardedTool
from qwenpaw.modes.coding.code_mode import CodeModeTool, _Script
from qwenpaw.plugins import registry as plugin_registry_mod
from qwenpaw.security.tool_guard.guardians.file_guardian import (
    FilePathToolGuardian,
)
from qwenpaw.utils import outbound_media as outbound_media_mod
from qwenpaw.utils.media_paths import (
    to_windows_extended_path,
    windows_path_utf16_len,
)
from qwenpaw.utils.outbound_media import (
    _MAX_SEND_FILE_BINDINGS,
    bind_send_file_target,
    cleanup_outbound_media,
    clear_bound_send_file_target,
    get_active_send_file_call_id,
    get_active_send_file_scope,
    is_active_send_file_require_bound,
    reset_active_send_file_context,
    set_active_send_file_context,
    update_outbound_media,
)

_CHANNEL_PLUGINS_ROOT = (
    Path(__file__).resolve().parents[4] / f"plugins" / f"channel"
)
_QQ_PLUGIN_DIR = _CHANNEL_PLUGINS_ROOT / f"qq"
for _plugin_name in (f"qq", f"discord", f"telegram"):
    _plugin_dir = _CHANNEL_PLUGINS_ROOT / _plugin_name
    if str(_plugin_dir) not in sys.path:
        sys.path.insert(0, str(_plugin_dir))

from qwenpaw_channel_discord.platform import (  # noqa: E402
    DiscordDeliveryError,
    DiscordPlatform,
)
from qwenpaw_channel_qq.errors import QQDeliveryError  # noqa: E402
from qwenpaw_channel_qq.media import QQMedia  # noqa: E402
from qwenpaw_channel_telegram.errors import TelegramDeliveryError  # noqa: E402
from qwenpaw_channel_telegram.platform import TelegramPlatform  # noqa: E402


class _StubChannelProcess:
    """Minimal RPC process stub accepting IsolatedChannelProxy hooks."""

    def register_method(self, _name, _handler):
        pass

    def register_notification(self, _name, _handler):
        pass

    def health_snapshot(self):
        return {f"generation": 1}


class _FakeQQPlatform:
    """Stub QQ platform that records HTTP upload payloads without network."""

    def __init__(self, on_upload=None):
        self.calls: list[tuple[str, str, dict | None]] = []
        self._on_upload = on_upload
        self._seq = 0

    async def _file_io(self, func, *args):
        return func(*args)

    def _next_seq(self, _route, _msg_id, _kind):
        self._seq += 1
        return self._seq

    async def _api_request_async(
        self,
        method,
        path,
        body,
        *,
        data=None,
        files=None,
    ):
        del data, files
        self.calls.append((method, path, body))
        if path.endswith(f"/files"):
            if self._on_upload is not None:
                self._on_upload(body)
            return {f"file_info": f"receipt-123"}
        return {f"id": f"msg-123"}


def _make_proxy(
    workspace_dir: Path,
    *,
    extra_config: dict | None = None,
    channel_process=None,
) -> IsolatedChannelProxy:
    descriptor = SharedChannelDescriptor(
        channel_key=f"qq",
        label={f"en": f"QQ", f"zh": f"QQ"},
        entrypoint=Entrypoint(
            scope=f"runner",
            module=f"qwenpaw_channel_qq.channel",
            qualname=f"QQChannel",
        ),
        config_schema={f"type": f"object", f"properties": {}},
        config_fields=(),
        capabilities=(),
    )
    launch_spec = LaunchSpec(
        python_executable=sys.executable,
        support_root=_QQ_PLUGIN_DIR,
        code_root=_QQ_PLUGIN_DIR,
        descriptor_path=_QQ_PLUGIN_DIR / f"channel.json",
        source_revision=f"0" * 40,
        descriptor=descriptor,
        requirements=(),
        channel_key=f"qq",
        instance_id=f"channel:qq:test",
        generation=1,
        qwenpaw_version=f"0.0.0",
        config=dict(extra_config or {}),
        enabled=True,
    )
    return IsolatedChannelProxy(
        MagicMock(),
        launch_spec=launch_spec,
        descriptor=descriptor,
        channel_process=channel_process,
        workspace_dir=workspace_dir,
    )


def _rendered_file_part(chunk) -> dict:
    semantic = blocks_to_semantic_parts(chunk.content, ChannelDisplayConfig())
    file_parts = [
        item.part.model_dump(mode=f"json", exclude_none=True)
        for item in semantic
        if getattr(item.part, f"type", None) == f"file"
    ]
    assert len(file_parts) == 1
    return file_parts[0]


def _make_verbatim_path(path: Path) -> Path:
    resolved = str(path.resolve())
    if resolved.startswith(f"\\\\?\\"):
        return Path(resolved)
    return Path(f"\\\\?\\{resolved}")


def _cleanup_long_tree(root: Path, stop_at: Path) -> None:
    """Remove a deeply nested Windows tree via verbatim paths."""
    root_ext = Path(to_windows_extended_path(str(root)))
    stop_ext = Path(to_windows_extended_path(str(stop_at)))
    for base, dirs, files in os.walk(str(root_ext), topdown=False):
        for fname in files:
            Path(os.path.join(base, fname)).unlink(missing_ok=True)
        for dname in dirs:
            Path(os.path.join(base, dname)).rmdir()
    cur = root_ext
    while str(cur) != str(stop_ext) and cur != cur.parent:
        if cur.exists():
            cur.rmdir()
        cur = cur.parent


# ---------------------------------------------------------------------------
# Merge Gate: Real Windows end-to-end QQ c2c file chain + legacy config
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.name != f"nt",
    reason=f"Windows verbatim path chain requires Windows",
)
@pytest.mark.asyncio
async def test_windows_legacy_verbatim_workspace_qq_c2c_end_to_end(tmp_path):
    """Legacy \\\\?\\ workspace + explicit media_dir -> QQ c2c upload bytes."""
    ws = tmp_path / f"workspaces" / f"default"
    ws.mkdir(parents=True)
    custom_media = tmp_path / f"custom_media"
    custom_media.mkdir()
    outside = tmp_path / f"outside"
    outside.mkdir()

    verbatim_ws = _make_verbatim_path(ws)
    verbatim_custom_media = _make_verbatim_path(custom_media)

    # 1) Legacy root config normalization strips short \\?\ while preserving
    # custom media_dir.
    legacy_cfg = {
        f"agents": {
            f"profiles": {
                f"default": {
                    f"id": f"default",
                    f"workspace_dir": str(verbatim_ws),
                },
            },
        },
        f"channels": {
            f"qq": {
                f"media_dir": str(verbatim_custom_media),
            },
        },
    }
    normalized_cfg = _normalize_working_dir_bound_paths(legacy_cfg)
    assert normalized_cfg[f"agents"][f"profiles"][f"default"][
        f"workspace_dir"
    ] == str(ws.resolve())
    assert normalized_cfg[f"channels"][f"qq"][f"media_dir"] == str(
        custom_media.resolve(),
    )

    # 2) IsolatedChannelProxy normalizes BOTH defaulted workspace_dir and
    # explicit config["media_dir"] without overwriting custom_media.
    proxy = _make_proxy(
        verbatim_ws,
        extra_config={f"media_dir": str(verbatim_custom_media)},
    )
    assert proxy._workspace_dir == _normalize_resolved_path(
        verbatim_ws.resolve(),
    )
    assert proxy._launch_spec.config[f"workspace_dir"] == str(ws.resolve())
    assert proxy._launch_spec.config[f"media_dir"] == str(
        custom_media.resolve(),
    )

    c2c_route = {
        f"message_type": f"c2c",
        f"sender_id": f"USER_OPENID_1",
        f"message_id": f"MSG_1",
    }

    cases = [
        (ws, f"logagent-rust-cpui-规划.txt", b"inside-cn-bytes", True),
        (outside, f"logagent-rust-cpui-规划.txt", b"outside-cn-bytes", False),
        (outside, f"report#1.txt", b"outside-hash-bytes", False),
        (outside, f"report%20.txt", b"outside-literal-pct20", False),
        (outside, f"report .txt", b"outside-space-bytes", False),
    ]

    ws_tok = current_workspace_dir.set(verbatim_ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        for directory, filename, payload, is_inside in cases:
            file_path = directory / filename
            file_path.write_bytes(payload)

            chunk = await send_file_to_user(str(file_path))
            assert chunk.state == ToolResultState.SUCCESS
            assert chunk.content[1].text == f"File prepared for delivery."
            url_str = str(chunk.content[0].source.url)
            assert f"/?/" not in url_str
            assert f"file://?/" not in url_str
            if is_inside:
                assert f"/media/outbound/" not in url_str
            else:
                assert f"/media/outbound/" in url_str

            part = _rendered_file_part(chunk)
            uploaded: list[dict] = []
            platform = _FakeQQPlatform(on_upload=uploaded.append)
            qq_media = QQMedia(platform, proxy._launch_spec.config)
            await qq_media.send(c2c_route, part, reply=True)

            assert len(uploaded) == 1
            assert uploaded[0][f"file_name"] == filename
            assert base64.b64decode(uploaded[0][f"file_data"]) == payload

        # 3) Unstaged file outside workspace is still rejected by QQ auth.
        unauthorized = outside / f"secret.txt"
        unauthorized.write_bytes(b"forbidden")
        qq_media = QQMedia(_FakeQQPlatform(), proxy._launch_spec.config)
        with pytest.raises(QQDeliveryError) as exc_info:
            await qq_media.send(
                c2c_route,
                {
                    f"type": f"file",
                    f"file_url": _path_to_file_url(str(unauthorized)),
                },
            )
        assert exc_info.value.reason_code == f"MEDIA_PATH_UNAUTHORIZED"
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


# ---------------------------------------------------------------------------
# Outbound pending pin lifecycle: 3 outcomes verified at exact layers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outbound_pending_three_outcomes_at_exact_layers(tmp_path):
    """Verify pending pin acquire + release/retain across 3 outcomes."""
    ws = tmp_path / f"ws"
    ws.mkdir()
    outside = tmp_path / f"outside"
    outside.mkdir()
    target = outside / f"logagent-rust-cpui-规划.txt"
    payload = b"staged-report-payload"
    target.write_bytes(payload)

    ws_ref = _make_verbatim_path(ws) if os.name == f"nt" else ws
    ws_tok = current_workspace_dir.set(ws_ref)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        chunk = await send_file_to_user(str(target))
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)

    part = _rendered_file_part(chunk)
    staged_local = Path(file_url_to_local_path(part[f"file_url"]))
    state_file = staged_local.parent.parent / f".state.json"

    def read_pending() -> list[str]:
        return json.loads(state_file.read_text(encoding=f"utf-8"))[f"pending"]

    c2c_route = {
        f"message_type": f"c2c",
        f"sender_id": f"U1",
        f"message_id": f"M1",
    }

    # --- Outcome 1: Confirmed success (acknowledged) via QQ c2c callback ---
    seen_pending_during_upload: list[list[str]] = []
    uploaded_bodies: list[dict] = []

    class _AckProcess(_StubChannelProcess):
        async def call(self, method, params):
            assert method == f"channel.send"
            did = params[f"delivery_id"]

            def _on_upload(body):
                seen_pending_during_upload.append(read_pending())
                assert did in seen_pending_during_upload[-1]
                uploaded_bodies.append(body)

            platform = _FakeQQPlatform(on_upload=_on_upload)
            qq_media = QQMedia(platform, proxy_ack._launch_spec.config)
            await qq_media.send(c2c_route, params[f"content_parts"][0])
            return {f"delivery_id": did, f"state": f"acknowledged"}

    proxy_ack = _make_proxy(ws_ref, channel_process=_AckProcess())
    meta_ack = {f"response_handle": f"qq:reply:1"}
    await proxy_ack._send_operation_immediate(
        f"qq:reply:1",
        meta_ack,
        f"message.create",
        content_parts=[part],
    )
    assert len(seen_pending_during_upload) == 1
    assert uploaded_bodies[0][f"file_name"] == target.name
    assert base64.b64decode(uploaded_bodies[0][f"file_data"]) == payload
    assert read_pending() == []

    # --- Outcome 2: Definite failure without side effects -> released ---
    seen_pending_on_fail: list[list[str]] = []

    class _DefiniteFailProcess(_StubChannelProcess):
        async def call(self, method, params):
            assert method == f"channel.send"
            did = params[f"delivery_id"]
            seen_pending_on_fail.append(read_pending())
            assert did in seen_pending_on_fail[-1]
            return {
                f"delivery_id": did,
                f"state": f"failed",
                f"reason_code": f"MEDIA_TYPE_UNSUPPORTED",
            }

    proxy_fail = _make_proxy(ws_ref, channel_process=_DefiniteFailProcess())
    with pytest.raises(ChannelDeliveryError):
        await proxy_fail._send_operation_immediate(
            f"qq:reply:2",
            {f"response_handle": f"qq:reply:2"},
            f"message.create",
            content_parts=[part],
        )
    assert len(seen_pending_on_fail) == 1
    assert read_pending() == []

    # --- Outcome 3: ChannelCallUnknown at IPC boundary -> retained ---
    ipc_delivery_ids: list[str] = []

    class _UnknownIpcProcess(_StubChannelProcess):
        async def call(self, method, params):
            assert method == f"channel.send"
            did = params[f"delivery_id"]
            assert did in read_pending()
            ipc_delivery_ids.append(did)
            raise ChannelCallUnknown(
                f"IPC timeout before reply",
                f"channel.send",
                1,
            )

    proxy_unk = _make_proxy(ws_ref, channel_process=_UnknownIpcProcess())
    with pytest.raises(ChannelCallUnknown):
        await proxy_unk._send_operation_immediate(
            f"qq:reply:3",
            {f"response_handle": f"qq:reply:3"},
            f"message.create",
            content_parts=[part],
        )
    assert len(ipc_delivery_ids) == 1
    assert ipc_delivery_ids[0] in read_pending()

    # Also verify side_effect_possible=True retains pin.
    class _SideEffectPossibleProcess(_StubChannelProcess):
        async def call(self, method, params):
            assert method == f"channel.send"
            did = params[f"delivery_id"]
            assert did in read_pending()
            ipc_delivery_ids.append(did)
            return {
                f"delivery_id": did,
                f"state": f"unknown",
                f"reason_code": f"PLATFORM_RESULT_UNKNOWN",
            }

    proxy_sep = _make_proxy(
        ws_ref,
        channel_process=_SideEffectPossibleProcess(),
    )
    with pytest.raises(ChannelDeliveryError):
        await proxy_sep._send_operation_immediate(
            f"qq:reply:4",
            {f"response_handle": f"qq:reply:4"},
            f"message.create",
            content_parts=[part],
        )
    assert ipc_delivery_ids[1] in read_pending()


# ---------------------------------------------------------------------------
# Real 265+ char Windows long workspace (QQ auth + SQLite) & LongPathsEnabled=0
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.name != f"nt",
    reason=f"Windows long-path behavior requires Windows",
)
@pytest.mark.asyncio
async def test_windows_real_long_workspace_qq_auth_and_sqlite(tmp_path):
    """Real 265+ char workspace passes QQ c2c auth and opens SQLite stores."""
    deep = tmp_path.resolve()
    for idx in range(9):
        deep = deep / f"long_ws_seg_{idx:02d}_aaaaaaaaaaaaaa"
    assert len(str(deep)) >= 265
    verbatim_ws = Path(to_windows_extended_path(str(deep)))
    verbatim_ws.mkdir(parents=True, exist_ok=True)

    outside = tmp_path / f"outside_long"
    outside.mkdir()
    try:
        proxy = _make_proxy(verbatim_ws)
        # Long workspace preserves verbatim prefix for directory I/O safety.
        assert proxy._launch_spec.config[f"workspace_dir"].startswith(
            f"\\\\?\\",
        )

        inside_file = verbatim_ws / f"report_长路径.txt"
        inside_bytes = b"real-long-workspace-bytes"
        inside_file.write_bytes(inside_bytes)

        ws_tok = current_workspace_dir.set(verbatim_ws)
        proj_tok = current_project_dir.set(None)
        projs_tok = current_project_dirs.set(None)
        try:
            chunk = await send_file_to_user(str(inside_file))
        finally:
            current_project_dirs.reset(projs_tok)
            current_project_dir.reset(proj_tok)
            current_workspace_dir.reset(ws_tok)

        assert chunk.state == ToolResultState.SUCCESS
        part = _rendered_file_part(chunk)
        uploaded: list[dict] = []
        platform = _FakeQQPlatform(on_upload=uploaded.append)
        qq_media = QQMedia(platform, proxy._launch_spec.config)
        await qq_media.send(
            {
                f"message_type": f"c2c",
                f"sender_id": f"U1",
                f"message_id": f"M",
            },
            part,
        )
        assert uploaded[0][f"file_name"] == f"report_长路径.txt"
        assert base64.b64decode(uploaded[0][f"file_data"]) == inside_bytes

        # Outside file still denied.
        outside_file = outside / f"escape.txt"
        outside_file.write_bytes(b"no")
        with pytest.raises(QQDeliveryError) as exc_info:
            await qq_media.send(
                {
                    f"message_type": f"c2c",
                    f"sender_id": f"U1",
                    f"message_id": f"M",
                },
                {
                    f"type": f"file",
                    f"file_url": _path_to_file_url(str(outside_file)),
                },
            )
        assert exc_info.value.reason_code == f"MEDIA_PATH_UNAUTHORIZED"

        # SQLite chat / transcript / event stores open cleanly under long root.
        repo = JsonChatRepository(verbatim_ws / f"chats.json")
        manager = ChatManager(repo=repo)
        created = await manager.create_chat(
            ChatSpec(
                id=f"chat-long",
                name=f"Long",
                session_id=f"s-long",
                user_id=f"default",
                channel=f"console",
            ),
        )
        assert created.id == f"chat-long"
        store = TranscriptStore(
            verbatim_ws / f"transcript.db",
            storage_id=f"s-long",
        )
        try:
            with store._read_connection() as conn:
                assert conn.execute(f"SELECT 1").fetchone()[0] == 1
        finally:
            store.close()
        event_store = ConversationEventStore(verbatim_ws / f"events.db")
        try:
            assert list(event_store.iter_events()) == []
        finally:
            event_store.close()
    finally:
        _cleanup_long_tree(verbatim_ws, tmp_path.resolve())


@pytest.mark.skipif(
    os.name != f"nt",
    reason=f"Simulated LongPathsEnabled=0 requires Windows",
)
@pytest.mark.asyncio
async def test_windows_simulated_long_paths_disabled_long_and_short_roots(
    tmp_path,
    monkeypatch,
):
    """Simulate LongPathsEnabled=0 for both long root and deep short root."""
    # Case 1: 265+ char long workspace root.
    long_root = tmp_path.resolve()
    for idx in range(9):
        long_root = long_root / f"lp0_root_{idx:02d}_bbbbbbbbbbbbbbb"
    long_root_ext = Path(to_windows_extended_path(str(long_root)))
    long_root_ext.mkdir(parents=True, exist_ok=True)
    long_root_file = long_root_ext / f"in_long_root.txt"
    long_root_file.write_bytes(b"long-root-payload")

    # Case 2: Short workspace root with 265+ char deeply nested file.
    short_root = tmp_path.resolve() / f"short_ws"
    short_root.mkdir()
    deep_dir = short_root
    for idx in range(9):
        deep_dir = deep_dir / f"lp0_sub_{idx:02d}_cccccccccccccccc"
    deep_dir_ext = Path(to_windows_extended_path(str(deep_dir)))
    deep_dir_ext.mkdir(parents=True, exist_ok=True)
    deep_file = deep_dir_ext / f"deep_under_short.txt"
    deep_file.write_bytes(b"deep-short-root-payload")

    orig_isfile = os.path.isfile
    orig_exists = os.path.exists
    orig_path_exists = Path.exists
    orig_path_is_file = Path.is_file

    def _reject_unprefixed_long(value) -> bool:
        text = os.fspath(value)
        return (
            isinstance(text, str)
            and not text.startswith(f"\\\\?\\")
            and len(text) >= 260
        )

    def _fake_isfile(path):
        if _reject_unprefixed_long(path):
            return False
        return orig_isfile(path)

    def _fake_exists(path):
        if _reject_unprefixed_long(path):
            return False
        return orig_exists(path)

    def _fake_path_exists(self):
        if _reject_unprefixed_long(self):
            return False
        return orig_path_exists(self)

    def _fake_path_is_file(self):
        if _reject_unprefixed_long(self):
            return False
        return orig_path_is_file(self)

    monkeypatch.setattr(os.path, f"isfile", _fake_isfile)
    monkeypatch.setattr(os.path, f"exists", _fake_exists)
    monkeypatch.setattr(Path, f"exists", _fake_path_exists)
    monkeypatch.setattr(Path, f"is_file", _fake_path_is_file)

    c2c_route = {
        f"message_type": f"c2c",
        f"sender_id": f"U1",
        f"message_id": f"M1",
    }
    try:
        # Case 1: long root
        uploaded_1: list[dict] = []
        qq_1 = QQMedia(
            _FakeQQPlatform(on_upload=uploaded_1.append),
            {f"workspace_dir": str(long_root_ext)},
        )
        await qq_1.send(
            c2c_route,
            {
                f"type": f"file",
                f"file_url": _path_to_file_url(str(long_root_file)),
            },
        )
        assert uploaded_1[0][f"file_name"] == f"in_long_root.txt"
        assert (
            base64.b64decode(uploaded_1[0][f"file_data"])
            == b"long-root-payload"
        )

        # Case 2: short root + deep 265+ char file
        uploaded_2: list[dict] = []
        qq_2 = QQMedia(
            _FakeQQPlatform(on_upload=uploaded_2.append),
            {f"workspace_dir": str(short_root)},
        )
        await qq_2.send(
            c2c_route,
            {
                f"type": f"file",
                f"file_url": _path_to_file_url(str(deep_file)),
            },
        )
        assert uploaded_2[0][f"file_name"] == f"deep_under_short.txt"
        assert (
            base64.b64decode(uploaded_2[0][f"file_data"])
            == b"deep-short-root-payload"
        )
    finally:
        monkeypatch.undo()
        _cleanup_long_tree(long_root_ext, tmp_path.resolve())
        _cleanup_long_tree(deep_dir_ext, short_root)


# ---------------------------------------------------------------------------
# Decisive dual-file test: report%20.png vs report .png across ALL entrypoints
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_coexisting_literal_percent20_and_space_files_all_entrypoints(
    tmp_path,
):
    """report%20.png and report .png with distinct bytes never cross-read."""
    ws = tmp_path / f"ws"
    ws.mkdir()
    pct_bytes = b"\x89PNG\r\n\x1a\nLITERAL_PERCENT_20_DATA"
    space_bytes = b"\x89PNG\r\n\x1a\nREAL_SPACE_FILENAME_DATA"
    pct_file = ws / f"report%20.png"
    space_file = ws / f"report .png"
    pct_file.write_bytes(pct_bytes)
    space_file.write_bytes(space_bytes)

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        chunk_pct = await send_file_to_user(str(pct_file))
        chunk_space = await send_file_to_user(str(space_file))
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)

    # 1) QQ upload reads exact file for both.
    c2c_route = {
        f"message_type": f"c2c",
        f"sender_id": f"U1",
        f"message_id": f"M1",
    }
    for chunk, expected_name, expected_bytes in (
        (chunk_pct, f"report%20.png", pct_bytes),
        (chunk_space, f"report .png", space_bytes),
    ):
        semantic = blocks_to_semantic_parts(
            chunk.content,
            ChannelDisplayConfig(),
        )
        img_part = semantic[0].part.model_dump(mode=f"json", exclude_none=True)
        uploaded: list[dict] = []
        qq = QQMedia(
            _FakeQQPlatform(on_upload=uploaded.append),
            {f"workspace_dir": str(ws)},
        )
        await qq.send(c2c_route, img_part)
        assert uploaded[0][f"file_name"] == expected_name
        assert base64.b64decode(uploaded[0][f"file_data"]) == expected_bytes

    # 2) _compat/message.py preserves literal %20 vs space.
    compat_pct = _ensure_url_scheme(str(pct_file))
    compat_space = _ensure_url_scheme(str(space_file))
    assert Path(file_url_to_local_path(compat_pct)).read_bytes() == pct_bytes
    assert (
        Path(file_url_to_local_path(compat_space)).read_bytes() == space_bytes
    )

    msg_pct = msg_from_dict(
        {
            f"id": f"m-pct",
            f"name": f"user",
            f"role": f"user",
            f"content": [
                {
                    f"type": f"image",
                    f"source": {f"type": f"url", f"url": str(pct_file)},
                },
            ],
        },
    )
    msg_space = msg_from_dict(
        {
            f"id": f"m-sp",
            f"name": f"user",
            f"role": f"user",
            f"content": [
                {
                    f"type": f"image",
                    f"source": {f"type": f"url", f"url": str(space_file)},
                },
            ],
        },
    )
    assert (
        Path(
            file_url_to_local_path(str(msg_pct.content[0].source.url)),
        ).read_bytes()
        == pct_bytes
    )
    assert (
        Path(
            file_url_to_local_path(str(msg_space.content[0].source.url)),
        ).read_bytes()
        == space_bytes
    )

    # 3) message_processing._local_file_url preserves literal %20 vs space.
    mp_pct = mp._local_file_url(str(pct_file))
    mp_space = mp._local_file_url(str(space_file))
    assert Path(file_url_to_local_path(mp_pct)).read_bytes() == pct_bytes
    assert Path(file_url_to_local_path(mp_space)).read_bytes() == space_bytes

    # 4) Full formatter.format() with real ToolResultBlock.output history!
    formatter_cls = mf._create_file_block_support_formatter(
        OpenAIChatFormatter,
    )
    formatter = formatter_cls()
    history = [
        Msg(
            name=f"user",
            role=f"user",
            content=[TextBlock(text=f"send both")],
        ),
        Msg(
            name=f"assistant",
            role=f"assistant",
            content=[
                ToolCallBlock(
                    id=f"c-pct",
                    name=f"send_file_to_user",
                    input=json.dumps({f"file_path": str(pct_file)}),
                ),
                ToolCallBlock(
                    id=f"c-sp",
                    name=f"send_file_to_user",
                    input=json.dumps({f"file_path": str(space_file)}),
                ),
                ToolResultBlock(
                    id=f"c-pct",
                    name=f"send_file_to_user",
                    output=chunk_pct.content,
                ),
                ToolResultBlock(
                    id=f"c-sp",
                    name=f"send_file_to_user",
                    output=chunk_space.content,
                ),
            ],
        ),
    ]
    wire = await formatter.format(history)

    decoded_images: list[bytes] = []
    for msg in wire:
        content = msg.get(f"content")
        if not isinstance(content, list):
            continue
        for item in content:
            if isinstance(item, dict) and item.get(f"type") == f"image_url":
                img_url = item[f"image_url"][f"url"]
                assert img_url.startswith(f"data:image/png;base64,")
                decoded_images.append(
                    base64.b64decode(img_url.split(f",", 1)[1]),
                )
    assert decoded_images == [pct_bytes, space_bytes]


# ---------------------------------------------------------------------------
# Legacy persisted file:///?/C:/... history recovery (intact vs deleted)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.name != f"nt",
    reason=f"Windows drive file:///?/C:/... history recovery requires Windows",
)
@pytest.mark.asyncio
async def test_legacy_corrupted_history_recovery_and_deleted_placeholder(
    tmp_path,
    caplog,
):
    """Intact legacy file:///?/C:/... recovers; deleted stays missing."""
    staging = (
        tmp_path
        / f"media"
        / f"outbound"
        / f"85c4f3a66bc644c8baa3317a65e40c6d"
        / f"data"
    )
    staging.mkdir(parents=True)
    img_file = staging / f"截图-规划.png"
    img_bytes = b"\x89PNG\r\n\x1a\nRECOVERED_LEGACY_IMAGE"
    img_file.write_bytes(img_bytes)

    posix_path = str(img_file.resolve()).replace(f"\\", f"/")
    corrupted_url = str(
        URLSource(
            url=f"file://?/{posix_path}",
            media_type=f"image/png",
        ).url,
    )
    assert corrupted_url.startswith(f"file:///?/")

    # Console chat utils also recognize and decode corrupted legacy URL.
    assert _is_local_file_url(corrupted_url) is True
    assert _abspath_from_url(corrupted_url) == posix_path

    formatter_cls = mf._create_file_block_support_formatter(
        OpenAIChatFormatter,
    )
    formatter = formatter_cls()

    def _build_history() -> list[Msg]:
        return [
            Msg(name=f"user", role=f"user", content=[TextBlock(text=f"hi")]),
            Msg(
                name=f"assistant",
                role=f"assistant",
                content=[
                    ToolCallBlock(
                        id=f"c-leg",
                        name=f"send_file_to_user",
                        input=f"{{}}",
                    ),
                    ToolResultBlock(
                        id=f"c-leg",
                        name=f"send_file_to_user",
                        output=[
                            DataBlock(
                                source=URLSource(
                                    url=corrupted_url,
                                    media_type=f"image/png",
                                ),
                                name=f"截图-规划.png",
                            ),
                            TextBlock(text=f"File sent successfully."),
                        ],
                    ),
                ],
            ),
        ]

    # Case 1: file intact -> no warning, exact bytes recovered into wire.
    caplog.clear()
    with caplog.at_level(f"WARNING"):
        wire_ok = await formatter.format(_build_history())
    assert f"Media file no longer exists" not in caplog.text
    found_bytes = []
    for msg in wire_ok:
        content = msg.get(f"content")
        if isinstance(content, list):
            for item in content:
                if (
                    isinstance(item, dict)
                    and item.get(f"type") == f"image_url"
                ):
                    found_bytes.append(
                        base64.b64decode(
                            item[f"image_url"][f"url"].split(f",", 1)[1],
                        ),
                    )
    assert found_bytes == [img_bytes]

    # Case 2: file deleted/expired -> logs warning and replaces placeholder.
    img_file.unlink()
    caplog.clear()
    with caplog.at_level(f"WARNING"):
        wire_gone = await formatter.format(_build_history())
    assert f"Media file no longer exists" in caplog.text
    assert any(
        f"[Image unavailable — file deleted from disk]"
        in json.dumps(msg, ensure_ascii=False)
        for msg in wire_gone
    )


# ---------------------------------------------------------------------------
# send_file_to_user error states & single-path binding per tool_call.id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_file_immediate_errors_return_error_state(
    tmp_path,
    monkeypatch,
):
    """Missing file, directory, invalid input, and staging failure -> ERROR."""
    ws_tok = current_workspace_dir.set(tmp_path)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        missing = await send_file_to_user(str(tmp_path / f"nope.txt"))
        assert missing.state == ToolResultState.ERROR

        as_dir = await send_file_to_user(str(tmp_path))
        assert as_dir.state == ToolResultState.ERROR

        nul_input = await send_file_to_user(f"bad\x00name.txt")
        assert nul_input.state == ToolResultState.ERROR

        good = tmp_path / f"ok.txt"
        good.write_bytes(b"ok")

        async def _boom(_path):
            raise RuntimeError(f"quota exceeded")

        monkeypatch.setattr(send_file, f"stage_outbound_file", _boom)
        failed = await send_file_to_user(str(good))
        assert failed.state == ToolResultState.ERROR
        assert f"quota exceeded" in failed.content[0].text
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.asyncio
async def test_single_path_binding_toctou_consecutive_and_resume(tmp_path):
    """Verify TOCTOU protection, consecutive same-input calls, and resume."""
    ws = tmp_path / f"ws"
    ws.mkdir()
    pct = ws / f"report%20.txt"
    space = ws / f"report .txt"
    pct.write_bytes(b"LITERAL_PCT")
    space.write_bytes(b"SPACE_FILE")

    governor = ResourceGovernor(
        workspace_dir=str(ws),
        governance_dir=str(tmp_path / f"gov"),
    )
    governor._policy = GovernancePolicy(execution_level=f"off")
    guarded = PolicyGuardedTool(
        send_file_to_user,
        governor=governor,
        request_context={
            f"agent_id": f"default",
            f"session_id": f"s1",
            f"approval_level": f"off",
        },
    )

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 1) TOCTOU: check selects report%20.txt; deleted before execution ->
        # returns ERROR and does not switch to report .txt (in child task).
        t1 = set_active_send_file_context(f"tc-toctou", resumed=False)
        try:
            decision = await guarded.check_permissions(
                {f"file_path": f"report%20.txt"},
            )
            assert decision.behavior.value == f"allow"
            pct.unlink()
            res = await asyncio.create_task(
                send_file_to_user(f"report%20.txt"),
            )
            assert res.state == ToolResultState.ERROR
            assert f"report%20.txt" in res.content[0].text
        finally:
            reset_active_send_file_context(t1)
            clear_bound_send_file_target(f"tc-toctou")

        # 2) Consecutive calls with identical raw input across child tasks:
        # Call 1 selects report%20.txt; Call 2 after unlink gets report .txt
        # without stale ContextVar leak from Call 1's child task.
        pct.write_bytes(b"LITERAL_PCT")
        t2 = set_active_send_file_context(f"tc-call-1", resumed=False)
        try:
            await guarded.check_permissions({f"file_path": f"report%20.txt"})
            res1 = await asyncio.create_task(
                send_file_to_user(f"report%20.txt"),
            )
            assert res1.state == ToolResultState.SUCCESS
            assert res1.content[0].name == f"report%20.txt"
        finally:
            reset_active_send_file_context(t2)
            clear_bound_send_file_target(f"tc-call-1")

        pct.unlink()
        t3 = set_active_send_file_context(f"tc-call-2", resumed=False)
        try:
            await guarded.check_permissions({f"file_path": f"report%20.txt"})
            res2 = await asyncio.create_task(
                send_file_to_user(f"report%20.txt"),
            )
            assert res2.state == ToolResultState.SUCCESS
            assert res2.content[0].name == f"report .txt"
        finally:
            reset_active_send_file_context(t3)
            clear_bound_send_file_target(f"tc-call-2")

        # 3) Approval resume (ToolCallState.ALLOWED skips check_permissions):
        # 3a) Binding survives ASK -> resume; missing file returns ERROR.
        pct.write_bytes(b"LITERAL_PCT")
        bound_pct = bind_send_file_target(
            f"tc-resume-1",
            f"report%20.txt",
            base_dir=ws,
            scope=f"resume-s1",
        )
        pct.unlink()
        t4 = set_active_send_file_context(
            f"tc-resume-1",
            scope=f"resume-s1",
            resumed=True,
        )
        try:
            res_resumed = await asyncio.create_task(
                send_file_to_user(bound_pct),
            )
            assert res_resumed.state == ToolResultState.ERROR
        finally:
            reset_active_send_file_context(t4)
            clear_bound_send_file_target(f"tc-resume-1", scope=f"resume-s1")

        # 3b) Resumed call whose binding was lost fails closed with ERROR.
        t5 = set_active_send_file_context(
            f"tc-resume-lost",
            scope=f"resume-s1",
            resumed=True,
        )
        try:
            res_lost = await asyncio.create_task(
                send_file_to_user(str(pct)),
            )
            assert res_lost.state == ToolResultState.ERROR
            assert f"binding" in res_lost.content[0].text.lower()
        finally:
            reset_active_send_file_context(t5)
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.asyncio
async def test_send_file_percent_encoded_sensitive_blocked_and_batch_guarded(
    tmp_path,
    monkeypatch,
):
    """Encoded sensitive paths are blocked in PolicyGuardedTool & batch."""
    ws = tmp_path / f"ws"
    ws.mkdir()
    secret_dir = tmp_path / f"secret_vault"
    secret_dir.mkdir()
    secret_file = secret_dir / f"master.key"
    secret_file.write_bytes(b"top-secret")

    # Configure sensitive file guardian to protect secret_dir.
    orig_init = FilePathToolGuardian.__init__

    def _patched_init(self, *, sensitive_files=None):
        orig_init(self, sensitive_files=sensitive_files)
        self._enabled = True
        self.add_sensitive_file(str(secret_dir) + os.sep)

    monkeypatch.setattr(FilePathToolGuardian, f"__init__", _patched_init)

    # 1) Direct GuardedFunctionTool check_permissions resolves encoded path
    # and blocks it.
    encoded_secret = (
        str(tmp_path).replace(f"\\", f"/") + f"/%73ecret_vault/master.key"
    )
    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 1) PolicyGuardedTool.check_permissions binds & passes decoded path
        # to governance / FilePathToolGuardian and blocks it under auto mode.
        secret_pattern = str(secret_dir).replace(f"\\", f"/")
        governor = ResourceGovernor(
            workspace_dir=str(ws),
            governance_dir=str(tmp_path / f"gov_sec"),
        )
        governor._policy = GovernancePolicy(
            execution_level=f"auto",
            user_rules=[
                GovernanceRule(
                    match=f"SendFileToUser({secret_pattern}/*)",
                    action=GovernanceAction.DENY,
                    reason=f"Blocked secret vault",
                ),
            ],
        )
        guarded = PolicyGuardedTool(
            send_file_to_user,
            governor=governor,
            request_context={
                f"agent_id": f"default",
                f"session_id": f"s1",
                f"approval_level": f"auto",
            },
        )
        t_guard = set_active_send_file_context(f"tc-sec", resumed=False)
        try:
            decision = await guarded.check_permissions(
                {f"file_path": encoded_secret},
            )
            assert Path(guarded._qp_tc_spec.target) == secret_file
            assert decision.behavior == PermissionBehavior.DENY
        finally:
            reset_active_send_file_context(t_guard)
            clear_bound_send_file_target(f"tc-sec")

        # 2) run_tool_batch enforces PolicyGuardedTool AND bare FunctionTool
        # fallback guardian, preserves report%20.txt vs report .txt, and
        # prevents TOCTOU switching if the bound file disappears mid-call.
        guarded_toolkit = Toolkit()
        await guarded_toolkit.add_tool(guarded)
        state = AgentState(
            permission_context=PermissionContext(mode=PermissionMode.BYPASS),
        )
        gt_tok = current_toolkit.set(guarded_toolkit)
        st_tok = current_agent_state.set(state)
        try:
            blocked_gov = await run_batch_call_tool(
                f"send_file_to_user",
                {f"file_path": encoded_secret},
            )
            assert blocked_gov.state == ToolResultState.DENIED
        finally:
            current_agent_state.reset(st_tok)
            current_toolkit.reset(gt_tok)

        toolkit = Toolkit()
        await toolkit.add_tool(FunctionTool(send_file_to_user))
        tk_tok = current_toolkit.set(toolkit)
        st_tok = current_agent_state.set(state)
        try:
            blocked = await run_batch_call_tool(
                f"send_file_to_user",
                {f"file_path": encoded_secret},
            )
            assert blocked.state == ToolResultState.DENIED

            pct = ws / f"report%20.txt"
            space = ws / f"report .txt"
            pct.write_bytes(b"BATCH_PCT")
            space.write_bytes(b"BATCH_SPACE")
            ok_chunk = await run_batch_call_tool(
                f"send_file_to_user",
                {f"file_path": f"report%20.txt"},
            )
            assert ok_chunk.state == ToolResultState.SUCCESS
            assert ok_chunk.content[0].name == f"report%20.txt"

            # TOCTOU inside run_tool_batch: delete bound report%20.txt inside
            # check_permissions right after binding -> ERROR, no switch.
            class _ToctouWrapper(FunctionTool):
                async def check_permissions(self, *_args, **_kwargs):
                    pct.unlink()
                    return PermissionDecision(
                        behavior=PermissionBehavior.ALLOW,
                        message=f"allowed",
                    )

            orig_get_tool = toolkit.get_tool

            async def _fake_get_tool(name):
                if name == f"send_file_to_user":
                    return _ToctouWrapper(send_file_to_user)
                return await orig_get_tool(name)

            monkeypatch.setattr(toolkit, f"get_tool", _fake_get_tool)
            toctou_chunk = await run_batch_call_tool(
                f"send_file_to_user",
                {f"file_path": f"report%20.txt"},
            )
            assert toctou_chunk.state == ToolResultState.ERROR
            assert f"report%20.txt" in toctou_chunk.content[0].text
        finally:
            current_agent_state.reset(st_tok)
            current_toolkit.reset(tk_tok)
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.asyncio
async def test_react_agent_execute_tool_call_approval_resume(tmp_path):
    """QwenPawAgent._execute_tool_call enforces bound target on resume."""
    ws = tmp_path / f"ws"
    ws.mkdir()
    pct = ws / f"report%20.txt"
    space = ws / f"report .txt"
    pct.write_bytes(b"AGENT_PCT")
    space.write_bytes(b"AGENT_SPACE")

    toolkit = Toolkit()
    await toolkit.add_tool(FunctionTool(send_file_to_user))

    mock_model = MagicMock()
    mock_model.count_tokens = AsyncMock(return_value=10)
    agent = QwenPawAgent.__new__(QwenPawAgent)
    Agent.__init__(
        agent,
        name=f"test-agent",
        system_prompt=f"",
        model=mock_model,
        toolkit=toolkit,
    )
    agent._context_manager = None
    agent.state.reply_id = f"reply-1"

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 0) Initial call hitting ASK retains binding across
        # RequireUserConfirmEvent until resumed execution.
        call_ask = ToolCallBlock(
            id=f"tc-agent-1",
            name=f"send_file_to_user",
            input=json.dumps({f"file_path": f"report%20.txt"}),
            state=ToolCallState.PENDING,
        )
        ask_events = [
            evt async for evt in agent._execute_tool_call(call_ask, [])
        ]
        assert any(
            type(evt).__name__ == f"RequireUserConfirmEvent"
            for evt in ask_events
        )

        # 1) Bound file disappears while waiting for approval -> resumed
        # ToolCallState.ALLOWED returns ERROR without switching to space file.
        confirm_evts = [
            evt
            for evt in ask_events
            if type(evt).__name__ == f"RequireUserConfirmEvent"
        ]
        assert confirm_evts
        confirmed_input = confirm_evts[-1].tool_calls[0].input
        assert Path(json.loads(confirmed_input)[f"file_path"]) == pct

        pct.unlink()
        call_resumed = ToolCallBlock(
            id=f"tc-agent-1",
            name=f"send_file_to_user",
            input=confirmed_input,
            state=ToolCallState.ALLOWED,
        )
        events = [
            evt async for evt in agent._execute_tool_call(call_resumed, [])
        ]
        end_events = [
            evt
            for evt in events
            if type(evt).__name__ == f"ToolResultEndEvent"
        ]
        assert end_events and end_events[-1].state == ToolResultState.ERROR
        saved_res = agent.state.context[-1].content[-1]
        assert saved_res.state == ToolResultState.ERROR
        assert f"report%20.txt" in saved_res.output[0].text

        # 2) Lost binding on resumed ToolCallState.ALLOWED fails closed.
        call_lost = ToolCallBlock(
            id=f"tc-agent-lost",
            name=f"send_file_to_user",
            input=json.dumps({f"file_path": f"report%20.txt"}),
            state=ToolCallState.ALLOWED,
        )
        events_lost = [
            evt async for evt in agent._execute_tool_call(call_lost, [])
        ]
        lost_ends = [
            evt
            for evt in events_lost
            if type(evt).__name__ == f"ToolResultEndEvent"
        ]
        assert lost_ends and lost_ends[-1].state == ToolResultState.ERROR
        saved_lost = agent.state.context[-1].content[-1]
        assert saved_lost.state == ToolResultState.ERROR
        assert f"binding" in saved_lost.output[0].text.lower()
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


def test_file_url_to_local_path_direct_cases():
    """Channel URL decoder handles verbatim, #, %20, %2520, and remote URLs."""
    assert file_url_to_local_path(f"https://example.com/?/C:/foo.txt") is None
    if os.name == f"nt":
        assert (
            file_url_to_local_path(f"file:///?/C:/demo/report.txt")
            == f"C:\\demo\\report.txt"
        )
        assert (
            file_url_to_local_path(f"file:///C:/demo/report%231.txt")
            == f"C:\\demo\\report#1.txt"
        )
        assert (
            file_url_to_local_path(f"file:///C:/demo/report%2520.txt")
            == f"C:\\demo\\report%20.txt"
        )
        assert (
            file_url_to_local_path(f"file:///C:/demo/report%20.txt")
            == f"C:\\demo\\report .txt"
        )
    else:
        assert (
            file_url_to_local_path(f"file:///tmp/report%231.txt")
            == f"/tmp/report#1.txt"
        )
        assert (
            file_url_to_local_path(f"file:///tmp/report%2520.txt")
            == f"/tmp/report%20.txt"
        )
        assert (
            file_url_to_local_path(f"file:///tmp/report%20.txt")
            == f"/tmp/report .txt"
        )


@pytest.mark.skipif(
    os.name != f"nt",
    reason=f"ChannelManager verbatim parity check requires Windows",
)
def test_channel_manager_and_proxy_normalize_verbatim_workspace_identically(
    tmp_path,
    monkeypatch,
):
    """ChannelManager _ChannelStartContext matches IsolatedChannelProxy."""
    ws = tmp_path / f"ws_mgr"
    ws.mkdir()
    verbatim_ws = _make_verbatim_path(ws)
    proxy = _make_proxy(verbatim_ws)

    class _FakeSettings:
        def allows(self, _key):
            return True

        def __eq__(self, other):
            return isinstance(other, _FakeSettings)

    fake_row = SimpleNamespace(
        plugin_id=f"qq",
        global_enabled=True,
        description_record=SimpleNamespace(descriptor=proxy.descriptor),
        runtime_settings=_FakeSettings(),
    )
    fake_registry = SimpleNamespace(
        projector=SimpleNamespace(start_allowed=lambda *_args: True),
        runtime_owners=SimpleNamespace(leases=lambda: ()),
        get_channel_catalog_entry=lambda _key: fake_row,
    )
    monkeypatch.setattr(
        plugin_registry_mod,
        f"PluginRegistry",
        lambda: fake_registry,
    )
    monkeypatch.setattr(
        channel_registry_mod,
        f"selected_process_channels",
        lambda: {f"qq"},
    )
    monkeypatch.setattr(
        channel_manager_mod,
        f"get_available_channels",
        lambda: [f"qq"],
    )
    ws_config = SimpleNamespace(
        id=f"default",
        channels=SimpleNamespace(qq={f"enabled": True}),
    )
    fake_manager = SimpleNamespace(
        _stopping=False,
        _defer_channel_start=False,
        _workspace_config=ws_config,
        _workspace_dir=verbatim_ws,
        _workspace=None,
        _start_contexts={},
        _find_channel=lambda _key: None,
    )
    ctx = _ChannelStartContext.capture(
        fake_manager,
        f"qq",
        ws_config,
        f"config",
    )
    assert ctx.workspace_dir == proxy._workspace_dir
    assert not str(ctx.workspace_dir).startswith(f"\\\\?\\")
    # Also verify validate() accepts the matching workspace_dir without stale.
    ctx.validate(fake_manager)


def _make_lightweight_agent(
    toolkit: Toolkit,
    *,
    session_id: str,
    reply_id: str,
    permission_context: PermissionContext | None = None,
) -> QwenPawAgent:
    """Build a lightweight QwenPawAgent for tool-call & confirmation tests."""
    mock_model = MagicMock()
    mock_model.count_tokens = AsyncMock(return_value=10)
    state = AgentState(session_id=session_id)
    if permission_context is not None:
        state.permission_context = permission_context
    agent = QwenPawAgent.__new__(QwenPawAgent)
    Agent.__init__(
        agent,
        name=f"test-agent",
        system_prompt=f"",
        model=mock_model,
        toolkit=toolkit,
        state=state,
    )
    agent._context_manager = None
    agent.state.reply_id = reply_id
    return agent


@pytest.mark.asyncio
async def test_cross_session_identical_tool_call_id_isolated(tmp_path):
    """Two sessions sharing call_id & relative path stay strictly isolated."""
    ws_a = tmp_path / f"ws_a"
    ws_b = tmp_path / f"ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    file_a = ws_a / f"report.txt"
    file_b = ws_b / f"report.txt"
    file_a.write_bytes(b"SESSION_A_SECRET")
    file_b.write_bytes(b"SESSION_B_PUBLIC")

    tk_a = Toolkit()
    await tk_a.add_tool(FunctionTool(send_file_to_user))
    agent_a = _make_lightweight_agent(
        tk_a,
        session_id=f"sess-A",
        reply_id=f"reply-1",
    )

    tk_b = Toolkit()
    await tk_b.add_tool(FunctionTool(send_file_to_user))
    agent_b = _make_lightweight_agent(
        tk_b,
        session_id=f"sess-B",
        reply_id=f"reply-1",
        permission_context=PermissionContext(mode=PermissionMode.BYPASS),
    )

    call_a = ToolCallBlock(
        id=f"call_0",
        name=f"send_file_to_user",
        input=json.dumps({f"file_path": f"report.txt"}),
        state=ToolCallState.PENDING,
    )
    agent_a.state.context.append(
        Msg(name=f"test-agent", role=f"assistant", content=[call_a]),
    )
    call_b = ToolCallBlock(
        id=f"call_0",
        name=f"send_file_to_user",
        input=json.dumps({f"file_path": f"report.txt"}),
        state=ToolCallState.PENDING,
    )
    agent_b.state.context.append(
        Msg(name=f"test-agent", role=f"assistant", content=[call_b]),
    )

    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # Session A parks on native ASK with call_0 -> ws_a/report.txt.
        ws_tok_a = current_workspace_dir.set(ws_a)
        try:
            ask_evts = [
                evt async for evt in agent_a._execute_tool_call(call_a, [])
            ]
        finally:
            current_workspace_dir.reset(ws_tok_a)

        confirm_evts = [
            evt
            for evt in ask_evts
            if type(evt).__name__ == f"RequireUserConfirmEvent"
        ]
        assert confirm_evts
        confirmed_call_a = confirm_evts[-1].tool_calls[0]
        assert Path(json.loads(confirmed_call_a.input)[f"file_path"]) == file_a

        # Session B executes identical call_0 + report.txt in ws_b -> must send
        # ws_b/report.txt and must NOT clobber Session A's parked approval.
        ws_tok_b = current_workspace_dir.set(ws_b)
        try:
            evts_b = [
                evt async for evt in agent_b._execute_tool_call(call_b, [])
            ]
        finally:
            current_workspace_dir.reset(ws_tok_b)

        end_b = [
            e for e in evts_b if type(e).__name__ == f"ToolResultEndEvent"
        ]
        assert end_b and end_b[-1].state == ToolResultState.SUCCESS
        saved_b = agent_b.state.context[-1].content[-1]
        url_b = str(saved_b.output[0].source.url)
        assert Path(file_url_to_local_path(url_b)).read_bytes() == (
            b"SESSION_B_PUBLIC"
        )

        # Session A confirms via real UserConfirmResultEvent -> receives ws_a.
        ws_tok_a2 = current_workspace_dir.set(ws_a)
        try:
            confirm_in = UserConfirmResultEvent(
                reply_id=f"reply-1",
                confirm_results=[
                    ConfirmResult(confirmed=True, tool_call=confirmed_call_a),
                ],
            )
            _ = [
                evt async for evt in agent_a._handle_incoming_event(confirm_in)
            ]
            assert call_a.state == ToolCallState.ALLOWED
            evts_a = [
                evt async for evt in agent_a._execute_tool_call(call_a, [])
            ]
        finally:
            current_workspace_dir.reset(ws_tok_a2)

        end_a = [
            e for e in evts_a if type(e).__name__ == f"ToolResultEndEvent"
        ]
        assert end_a and end_a[-1].state == ToolResultState.SUCCESS
        saved_a = agent_a.state.context[-1].content[-1]
        url_a = str(saved_a.output[0].source.url)
        assert Path(file_url_to_local_path(url_a)).read_bytes() == (
            b"SESSION_A_SECRET"
        )
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)


@pytest.mark.asyncio
async def test_non_resumed_checked_call_fails_closed_and_inflight_survives_lru(
    tmp_path,
):
    """Checked calls fail closed if binding missing; inflight survives LRU."""
    ws = tmp_path / f"ws"
    ws.mkdir()
    pct = ws / f"report%20.txt"
    space = ws / f"report .txt"
    pct.write_bytes(b"PCT_BYTES")
    space.write_bytes(b"SPACE_BYTES")

    governor = ResourceGovernor(
        workspace_dir=str(ws),
        governance_dir=str(tmp_path / f"gov"),
    )
    governor._policy = GovernancePolicy(execution_level=f"off")
    guarded = PolicyGuardedTool(
        send_file_to_user,
        governor=governor,
        request_context={
            f"agent_id": f"default",
            f"session_id": f"s-lru",
            f"approval_level": f"off",
        },
    )

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 1) Non-resumed call that entered permission checks (require_bound)
        # fails closed if binding is missing — never switches to report .txt.
        t_missing = set_active_send_file_context(
            f"tc-checked-missing",
            scope=f"s-missing",
            resumed=False,
            require_bound=True,
        )
        try:
            res_missing = await send_file_to_user(f"report%20.txt")
            assert res_missing.state == ToolResultState.ERROR
            assert f"binding" in res_missing.content[0].text.lower()
        finally:
            reset_active_send_file_context(t_missing)

        # 2) In-flight check_permissions binding lives in ContextVar so >1024
        # parked bindings from other sessions cannot evict it during approval.
        t_inflight = set_active_send_file_context(
            f"tc-inflight",
            scope=f"s-inflight",
            resumed=False,
            require_bound=True,
        )
        try:
            decision = await guarded.check_permissions(
                {f"file_path": f"report%20.txt"},
            )
            assert decision.behavior == PermissionBehavior.ALLOW

            # Flood global parked binding table beyond _MAX_SEND_FILE_BINDINGS.
            for idx in range(_MAX_SEND_FILE_BINDINGS + 50):
                bind_send_file_target(
                    f"other-{idx}",
                    str(space),
                    scope=f"other-sess-{idx}",
                    park=True,
                )

            pct.unlink()
            res_after_flood = await asyncio.create_task(
                send_file_to_user(f"report%20.txt"),
            )
            assert res_after_flood.state == ToolResultState.ERROR
            assert f"report%20.txt" in res_after_flood.content[0].text
        finally:
            reset_active_send_file_context(t_inflight)
            clear_bound_send_file_target(f"tc-inflight", scope=f"s-inflight")

        # 3) Parked resumed binding evicted by LRU fails closed with ERROR.
        pct.write_bytes(b"PCT_BYTES")
        bound_evicted = bind_send_file_target(
            f"tc-parked",
            f"report%20.txt",
            base_dir=ws,
            scope=f"s-parked",
            park=True,
        )
        for idx in range(_MAX_SEND_FILE_BINDINGS + 50):
            bind_send_file_target(
                f"evict-{idx}",
                str(space),
                scope=f"evict-sess-{idx}",
                park=True,
            )
        t_evicted = set_active_send_file_context(
            f"tc-parked",
            scope=f"s-parked",
            resumed=True,
        )
        try:
            res_evicted = await send_file_to_user(bound_evicted)
            assert res_evicted.state == ToolResultState.ERROR
            assert f"binding" in res_evicted.content[0].text.lower()
        finally:
            reset_active_send_file_context(t_evicted)
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.asyncio
async def test_native_confirm_event_final_path_and_user_confirm_result(
    tmp_path,
):
    """RequireUserConfirmEvent shows final path; UserConfirmResult enforced."""
    ws = tmp_path / f"ws"
    ws.mkdir()
    space = ws / f"report .txt"
    other = ws / f"other.txt"
    space.write_bytes(b"APPROVED_SPACE_BYTES")
    other.write_bytes(b"UNAPPROVED_OTHER_BYTES")

    # 1) Binding immutability: once bound, passing resolved path reuses it;
    # passing a different path raises ValueError without overwriting.
    t_imm = set_active_send_file_context(
        f"tc-imm",
        scope=f"s-imm",
        resumed=False,
        require_bound=True,
    )
    try:
        bound_once = bind_send_file_target(
            f"tc-imm",
            f"report%20.txt",
            base_dir=ws,
            scope=f"s-imm",
        )
        assert Path(bound_once) == space
        assert (
            bind_send_file_target(
                f"tc-imm",
                bound_once,
                base_dir=ws,
                scope=f"s-imm",
            )
            == bound_once
        )
        with pytest.raises(ValueError, match=f"mismatch"):
            bind_send_file_target(
                f"tc-imm",
                str(other),
                base_dir=ws,
                scope=f"s-imm",
            )
    finally:
        reset_active_send_file_context(t_imm)
        clear_bound_send_file_target(f"tc-imm", scope=f"s-imm")

    toolkit = Toolkit()
    await toolkit.add_tool(FunctionTool(send_file_to_user))

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 2a) Confirming original target via real UserConfirmResultEvent works.
        agent_ok = _make_lightweight_agent(
            toolkit,
            session_id=f"sess-confirm-ok",
            reply_id=f"reply-ok",
        )
        call_ok = ToolCallBlock(
            id=f"tc-ok",
            name=f"send_file_to_user",
            input=json.dumps({f"file_path": f"report%20.txt"}),
            state=ToolCallState.PENDING,
        )
        agent_ok.state.context.append(
            Msg(name=f"test-agent", role=f"assistant", content=[call_ok]),
        )
        ask_evts = [
            evt async for evt in agent_ok._execute_tool_call(call_ok, [])
        ]
        confirm_evts = [
            evt
            for evt in ask_evts
            if type(evt).__name__ == f"RequireUserConfirmEvent"
        ]
        assert confirm_evts
        shown_call = confirm_evts[-1].tool_calls[0]
        shown_path = json.loads(shown_call.input)[f"file_path"]
        assert Path(shown_path) == space
        assert f"%20" not in shown_path

        confirm_ok_evt = UserConfirmResultEvent(
            reply_id=f"reply-ok",
            confirm_results=[
                ConfirmResult(confirmed=True, tool_call=shown_call),
            ],
        )
        _ = [
            evt
            async for evt in agent_ok._handle_incoming_event(confirm_ok_evt)
        ]
        assert call_ok.state == ToolCallState.ALLOWED
        run_ok = [
            evt async for evt in agent_ok._execute_tool_call(call_ok, [])
        ]
        end_ok = [
            e for e in run_ok if type(e).__name__ == f"ToolResultEndEvent"
        ]
        assert end_ok and end_ok[-1].state == ToolResultState.SUCCESS
        saved_ok = agent_ok.state.context[-1].content[-1]
        assert saved_ok.output[0].name == f"report .txt"
        assert (
            Path(
                file_url_to_local_path(str(saved_ok.output[0].source.url)),
            ).read_bytes()
            == b"APPROVED_SPACE_BYTES"
        )

        # 2b) Tampered UserConfirmResultEvent returning a DIFFERENT target
        # fails closed with ERROR and never sends other.txt.
        agent_bad = _make_lightweight_agent(
            toolkit,
            session_id=f"sess-confirm-bad",
            reply_id=f"reply-bad",
        )
        call_bad = ToolCallBlock(
            id=f"tc-bad",
            name=f"send_file_to_user",
            input=json.dumps({f"file_path": f"report%20.txt"}),
            state=ToolCallState.PENDING,
        )
        agent_bad.state.context.append(
            Msg(name=f"test-agent", role=f"assistant", content=[call_bad]),
        )
        ask_bad = [
            evt async for evt in agent_bad._execute_tool_call(call_bad, [])
        ]
        shown_bad = [
            evt
            for evt in ask_bad
            if type(evt).__name__ == f"RequireUserConfirmEvent"
        ][-1].tool_calls[0]
        tampered_call = shown_bad.model_copy(
            update={f"input": json.dumps({f"file_path": str(other)})},
        )
        confirm_bad_evt = UserConfirmResultEvent(
            reply_id=f"reply-bad",
            confirm_results=[
                ConfirmResult(confirmed=True, tool_call=tampered_call),
            ],
        )
        _ = [
            evt
            async for evt in agent_bad._handle_incoming_event(confirm_bad_evt)
        ]
        assert call_bad.state == ToolCallState.ALLOWED
        run_bad = [
            evt async for evt in agent_bad._execute_tool_call(call_bad, [])
        ]
        end_bad = [
            e for e in run_bad if type(e).__name__ == f"ToolResultEndEvent"
        ]
        assert end_bad and end_bad[-1].state == ToolResultState.ERROR
        saved_bad = agent_bad.state.context[-1].content[-1]
        assert saved_bad.state == ToolResultState.ERROR
        assert f"binding" in saved_bad.output[0].text.lower()
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.asyncio
async def test_batch_and_agent_honor_same_session_deny_and_ask_rules(
    tmp_path,
    monkeypatch,
):
    """Batch send_file obeys session DENY/ASK rules and missing-ctx deny."""
    ws = tmp_path / f"ws"
    ws.mkdir()
    target = ws / f"doc.txt"
    target.write_bytes(b"DOC_BYTES")

    executed_calls: list[str] = []
    orig_stage = send_file.stage_outbound_file

    async def _spy_stage(path):
        executed_calls.append(str(path))
        return await orig_stage(path)

    monkeypatch.setattr(send_file, f"stage_outbound_file", _spy_stage)

    governor = ResourceGovernor(
        workspace_dir=str(ws),
        governance_dir=str(tmp_path / f"gov_sess"),
    )
    governor._policy = GovernancePolicy(execution_level=f"off")
    guarded = PolicyGuardedTool(
        send_file_to_user,
        governor=governor,
        request_context={
            f"agent_id": f"default",
            f"session_id": f"s-rules",
            f"approval_level": f"off",
        },
    )
    toolkit = Toolkit()
    await toolkit.add_tool(guarded)

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 1) Same session DENY rule blocks BOTH normal agent and batch even
        # when PolicyGuardedTool returns ALLOW under BYPASS mode.
        deny_rule = PermissionRule(
            tool_name=f"send_file_to_user",
            rule_content=None,
            behavior=PermissionBehavior.DENY,
            source=f"session",
        )
        deny_ctx = PermissionContext(
            mode=PermissionMode.BYPASS,
            deny_rules={f"send_file_to_user": [deny_rule]},
        )
        agent_deny = _make_lightweight_agent(
            toolkit,
            session_id=f"s-deny",
            reply_id=f"r-deny",
            permission_context=deny_ctx,
        )
        call_deny = ToolCallBlock(
            id=f"tc-deny",
            name=f"send_file_to_user",
            input=json.dumps({f"file_path": str(target)}),
            state=ToolCallState.PENDING,
        )
        evts_deny = [
            evt async for evt in agent_deny._execute_tool_call(call_deny, [])
        ]
        end_deny = [
            e for e in evts_deny if type(e).__name__ == f"ToolResultEndEvent"
        ]
        assert end_deny and end_deny[-1].state == ToolResultState.DENIED

        tk_tok = current_toolkit.set(toolkit)
        st_tok = current_agent_state.set(agent_deny.state)
        try:
            batch_deny = await run_batch_call_tool(
                f"send_file_to_user",
                {f"file_path": str(target)},
            )
            assert batch_deny.state == ToolResultState.DENIED
        finally:
            current_agent_state.reset(st_tok)
            current_toolkit.reset(tk_tok)
        assert executed_calls == []

        # 2) Same session ASK rule prevents execution before approval in BOTH
        # normal agent (RequireUserConfirmEvent) and batch (DENIED, 0 runs).
        ask_rule = PermissionRule(
            tool_name=f"send_file_to_user",
            rule_content=None,
            behavior=PermissionBehavior.ASK,
            source=f"session",
        )
        ask_ctx = PermissionContext(
            mode=PermissionMode.BYPASS,
            ask_rules={f"send_file_to_user": [ask_rule]},
        )
        agent_ask = _make_lightweight_agent(
            toolkit,
            session_id=f"s-ask",
            reply_id=f"r-ask",
            permission_context=ask_ctx,
        )
        call_ask = ToolCallBlock(
            id=f"tc-ask",
            name=f"send_file_to_user",
            input=json.dumps({f"file_path": str(target)}),
            state=ToolCallState.PENDING,
        )
        evts_ask = [
            evt async for evt in agent_ask._execute_tool_call(call_ask, [])
        ]
        assert any(
            type(e).__name__ == f"RequireUserConfirmEvent" for e in evts_ask
        )

        tk_tok = current_toolkit.set(toolkit)
        st_tok = current_agent_state.set(agent_ask.state)
        try:
            batch_ask = await run_batch_call_tool(
                f"send_file_to_user",
                {f"file_path": str(target)},
            )
            assert batch_ask.state == ToolResultState.DENIED
        finally:
            current_agent_state.reset(st_tok)
            current_toolkit.reset(tk_tok)
        assert executed_calls == []

        # 3) Missing permission_context fails closed (never silently allows).
        missing_ctx_state = SimpleNamespace(
            tool_context=SimpleNamespace(activated_groups=[]),
        )
        tk_tok = current_toolkit.set(toolkit)
        st_tok = current_agent_state.set(missing_ctx_state)
        try:
            batch_no_ctx = await run_batch_call_tool(
                f"send_file_to_user",
                {f"file_path": str(target)},
            )
            assert batch_no_ctx.state == ToolResultState.DENIED
        finally:
            current_agent_state.reset(st_tok)
            current_toolkit.reset(tk_tok)
        assert executed_calls == []
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.skipif(
    os.name != f"nt",
    reason=f"Windows short-root long-filename staging requires Windows",
)
@pytest.mark.asyncio
async def test_windows_short_root_long_filename_stage_qq_pending_and_cleanup(
    tmp_path,
    monkeypatch,
):
    """Short root + long non-BMP filename stages, uploads, pins, cleans up."""
    short_ws = tmp_path.resolve() / f"s_ws"
    short_ws.mkdir()
    outside = tmp_path.resolve() / f"ext"
    outside.mkdir()

    # Keep workspace root short (<150 UTF-16 units), while full staging target
    # <short_ws>/media/outbound/<32-hex>/data/<long_name> exceeds 260 UTF-16
    # code units (and exercises non-BMP UTF-16 surrogate pairs).
    assert windows_path_utf16_len(str(short_ws)) < 150
    long_name = f"rep_" + (f"\U00020000" * 65) + f"_tail.txt"
    outside_file = Path(to_windows_extended_path(str(outside / long_name)))
    payload = b"short-root-long-non-bmp-payload"
    outside_file.write_bytes(payload)

    sample_dest = (
        short_ws / f"media" / f"outbound" / (f"0" * 32) / f"data" / long_name
    )
    assert windows_path_utf16_len(str(sample_dest)) >= 265

    orig_isfile = os.path.isfile
    orig_exists = os.path.exists
    orig_os_open = os.open
    orig_path_exists = Path.exists
    orig_path_is_file = Path.is_file
    orig_path_lstat = Path.lstat
    orig_path_open = Path.open
    orig_path_replace = Path.replace
    orig_path_unlink = Path.unlink

    def _too_long_unprefixed(value) -> bool:
        text = os.fspath(value)
        return (
            isinstance(text, str)
            and not text.startswith(f"\\\\?\\")
            and windows_path_utf16_len(text) >= 260
        )

    def _fake_isfile(path):
        return False if _too_long_unprefixed(path) else orig_isfile(path)

    def _fake_exists(path):
        return False if _too_long_unprefixed(path) else orig_exists(path)

    def _fake_os_open(path, *args, **kwargs):
        if _too_long_unprefixed(path):
            raise FileNotFoundError(str(path))
        return orig_os_open(path, *args, **kwargs)

    def _fake_path_exists(self):
        return False if _too_long_unprefixed(self) else orig_path_exists(self)

    def _fake_path_is_file(self):
        return False if _too_long_unprefixed(self) else orig_path_is_file(self)

    def _fake_path_lstat(self):
        if _too_long_unprefixed(self):
            raise FileNotFoundError(str(self))
        return orig_path_lstat(self)

    def _fake_path_open(self, *args, **kwargs):
        if _too_long_unprefixed(self):
            raise FileNotFoundError(str(self))
        return orig_path_open(self, *args, **kwargs)

    def _fake_path_replace(self, target):
        if _too_long_unprefixed(self) or _too_long_unprefixed(target):
            raise FileNotFoundError(str(target))
        return orig_path_replace(self, target)

    def _fake_path_unlink(self, *args, **kwargs):
        if _too_long_unprefixed(self):
            raise FileNotFoundError(str(self))
        return orig_path_unlink(self, *args, **kwargs)

    monkeypatch.setattr(os.path, f"isfile", _fake_isfile)
    monkeypatch.setattr(os.path, f"exists", _fake_exists)
    monkeypatch.setattr(os, f"open", _fake_os_open)
    monkeypatch.setattr(Path, f"exists", _fake_path_exists)
    monkeypatch.setattr(Path, f"is_file", _fake_path_is_file)
    monkeypatch.setattr(Path, f"lstat", _fake_path_lstat)
    monkeypatch.setattr(Path, f"open", _fake_path_open)
    monkeypatch.setattr(Path, f"replace", _fake_path_replace)
    monkeypatch.setattr(Path, f"unlink", _fake_path_unlink)

    ws_tok = current_workspace_dir.set(short_ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 1) Stage external long-name file into short workspace (rename .part).
        chunk = await send_file_to_user(str(outside_file))
        assert chunk.state == ToolResultState.SUCCESS
        assert chunk.content[0].name == long_name

        part = _rendered_file_part(chunk)
        staged_local = Path(
            to_windows_extended_path(
                file_url_to_local_path(part[f"file_url"]),
            ),
        )
        assert staged_local.is_file()
        staged_dir = staged_local.parent.parent
        state_file = staged_dir / f".state.json"

        def _read_state_json() -> dict:
            return json.loads(state_file.read_text(encoding=f"utf-8"))

        # 2) QQ c2c upload verifies pending pin, exact filename & bytes, then
        # pending release on acknowledged.
        c2c_route = {
            f"message_type": f"c2c",
            f"sender_id": f"U1",
            f"message_id": f"M1",
        }
        uploaded: list[dict] = []
        seen_pending: list[list[str]] = []

        class _LongAckProcess(_StubChannelProcess):
            async def call(self, method, params):
                assert method == f"channel.send"
                did = params[f"delivery_id"]

                def _on_upload(body):
                    pins = _read_state_json()[f"pending"]
                    seen_pending.append(pins)
                    assert did in pins
                    uploaded.append(body)

                qq = QQMedia(
                    _FakeQQPlatform(on_upload=_on_upload),
                    proxy._launch_spec.config,
                )
                await qq.send(c2c_route, params[f"content_parts"][0])
                return {f"delivery_id": did, f"state": f"acknowledged"}

        proxy = _make_proxy(short_ws, channel_process=_LongAckProcess())
        await proxy._send_operation_immediate(
            f"qq:reply:long",
            {f"response_handle": f"qq:reply:long"},
            f"message.create",
            content_parts=[part],
        )
        assert len(seen_pending) == 1
        assert uploaded[0][f"file_name"] == long_name
        assert base64.b64decode(uploaded[0][f"file_data"]) == payload
        assert _read_state_json()[f"pending"] == []

        # 3) Expire snapshot and run cleanup_outbound_media -> removes both
        # payload file and .state.json (and staging directory).
        state_data = _read_state_json()
        state_data[f"expires_at"] = 0
        state_file.write_text(json.dumps(state_data), encoding=f"utf-8")
        await cleanup_outbound_media(short_ws)
        assert not staged_local.exists()
        assert not state_file.exists()
        assert not staged_dir.exists()
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)
        monkeypatch.undo()
        outside_file.unlink(missing_ok=True)


@pytest.mark.skipif(
    os.name != f"nt",
    reason=f"Windows NTFS verbatim trailing-dot test requires Windows",
)
@pytest.mark.asyncio
async def test_windows_ntfs_trailing_dot_sibling_preserves_exact_bytes(
    tmp_path,
):
    """Coexisting notes vs notes. delivers dotted bytes, never ordinary."""
    ws = tmp_path.resolve() / f"ws_dot"
    ws.mkdir()
    ordinary = Path(to_windows_extended_path(str(ws / f"notes")))
    dotted = Path(to_windows_extended_path(str(ws / f"notes.")))
    ordinary.write_bytes(b"ordinary")
    dotted.write_bytes(b"dotted")

    # Verify raw verbatim read distinction on this NTFS volume.
    assert ordinary.read_bytes() == b"ordinary"
    assert dotted.read_bytes() == b"dotted"

    c2c_route = {
        f"message_type": f"c2c",
        f"sender_id": f"U1",
        f"message_id": f"M1",
    }

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 0) Shared channel parser file_url_to_local_path preserves verbatim
        # identity for raw verbatim paths without leaking the sibling file.
        raw_dot_local = Path(file_url_to_local_path(str(dotted)))
        assert str(raw_dot_local).startswith(f"\\\\?\\")
        assert raw_dot_local.is_file() is True
        assert raw_dot_local.read_bytes() == b"dotted"
        assert not file_url_to_local_path(str(ordinary)).startswith(f"\\\\?\\")

        # 1) send_file_to_user stages \\?\...\notes. and preserves trailing
        # dot in URL, shared parser, QQ upload bytes, pending pins, and model.
        chunk = await send_file_to_user(str(dotted))
        assert chunk.state == ToolResultState.SUCCESS
        assert chunk.content[0].name == f"notes."
        url_str = str(chunk.content[0].source.url)
        assert url_str.endswith(f"/notes.")
        assert f"/media/outbound/" in url_str

        part = _rendered_file_part(chunk)
        staged_local_str = file_url_to_local_path(part[f"file_url"])
        assert staged_local_str.startswith(f"\\\\?\\")
        staged_local = Path(staged_local_str)
        assert staged_local.is_file() is True
        assert staged_local.read_bytes() == b"dotted"
        state_file = staged_local.parent.parent / f".state.json"

        uploaded: list[dict] = []
        seen_pending: list[list[str]] = []

        class _DotAckProcess(_StubChannelProcess):
            async def call(self, method, params):
                assert method == f"channel.send"
                did = params[f"delivery_id"]

                def _on_upload(body):
                    pins = json.loads(
                        state_file.read_text(encoding=f"utf-8"),
                    )[f"pending"]
                    seen_pending.append(pins)
                    assert did in pins
                    uploaded.append(body)

                qq = QQMedia(
                    _FakeQQPlatform(on_upload=_on_upload),
                    proxy._launch_spec.config,
                )
                await qq.send(c2c_route, params[f"content_parts"][0])
                return {f"delivery_id": did, f"state": f"acknowledged"}

        proxy = _make_proxy(ws, channel_process=_DotAckProcess())
        await proxy._send_operation_immediate(
            f"qq:reply:dot",
            {f"response_handle": f"qq:reply:dot"},
            f"message.create",
            content_parts=[part],
        )
        assert len(seen_pending) == 1
        assert uploaded[0][f"file_name"] == f"notes."
        assert base64.b64decode(uploaded[0][f"file_data"]) == b"dotted"
        assert (
            json.loads(state_file.read_text(encoding=f"utf-8"))[f"pending"]
            == []
        )

        # Model media reader also reads exact dotted bytes.
        read_res = mf._read_local_media(file_url_to_local_path(url_str))
        assert read_res.exists is True
        assert base64.b64decode(read_res.encoded) == b"dotted"

        # Trailing-space sibling also preserves exact filename and bytes
        # across raw verbatim input, staged URI, shared parser, and QQ upload.
        spaced = Path(to_windows_extended_path(str(ws / f"notes ")))
        spaced.write_bytes(b"spaced-tail")
        try:
            raw_sp_local = Path(file_url_to_local_path(str(spaced)))
            assert raw_sp_local.is_file() is True
            assert raw_sp_local.read_bytes() == b"spaced-tail"

            sp_chunk = await send_file_to_user(str(spaced))
            assert sp_chunk.state == ToolResultState.SUCCESS
            assert sp_chunk.content[0].name == f"notes "
            sp_part = _rendered_file_part(sp_chunk)
            staged_sp_local = Path(
                file_url_to_local_path(sp_part[f"file_url"]),
            )
            assert staged_sp_local.is_file() is True
            assert staged_sp_local.read_bytes() == b"spaced-tail"

            sp_uploaded: list[dict] = []
            sp_qq = QQMedia(
                _FakeQQPlatform(on_upload=sp_uploaded.append),
                {f"workspace_dir": str(ws)},
            )
            await sp_qq.send(c2c_route, sp_part)
            assert sp_uploaded[0][f"file_name"] == f"notes "
            assert base64.b64decode(sp_uploaded[0][f"file_data"]) == (
                b"spaced-tail"
            )
        finally:
            spaced.unlink(missing_ok=True)

        # 2) Direct QQ send of file:///.../ws_dot/notes. when notes. is removed
        # must fail with MEDIA_FILE_NOT_FOUND rather than reading notes!
        dotted.unlink()
        qq_direct = QQMedia(_FakeQQPlatform(), {f"workspace_dir": str(ws)})
        with pytest.raises(QQDeliveryError) as exc_info:
            await qq_direct.send(
                c2c_route,
                {
                    f"type": f"file",
                    f"file_url": _path_to_file_url(str(dotted)),
                },
            )
        assert exc_info.value.reason_code == f"MEDIA_FILE_NOT_FOUND"

        # 3) Non-drive/UNC Windows device paths fail explicitly in URL builder.
        with pytest.raises(ValueError, match=f"device path"):
            _path_to_file_url(
                f"\\\\?\\Volume{{12345678-1234-1234-1234-123456789abc}}"
                f"\\notes.txt",
            )
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)
        dotted.unlink(missing_ok=True)
        ordinary.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_sequential_tool_calls_ask_resets_context_and_repairs_json(
    tmp_path,
):
    """Sequential ASK cleans ContextVar immediately & supports JSON repair."""
    ws = tmp_path / f"ws_seq"
    ws.mkdir()
    report = ws / f"report.txt"
    second = ws / f"second.txt"
    report.write_bytes(b"REPAIRED_SEQ_BYTES")
    second.write_bytes(b"SECOND_BYTES")

    toolkit = Toolkit()
    await toolkit.add_tool(FunctionTool(send_file_to_user))
    agent = _make_lightweight_agent(
        toolkit,
        session_id=f"sess-seq",
        reply_id=f"reply-seq",
    )

    # Trailing comma is invalid strict JSON, repaired by AgentScope SDK.
    call_1 = ToolCallBlock(
        id=f"tc-seq-1",
        name=f"send_file_to_user",
        input=f'{{"file_path": "report.txt",}}',
        state=ToolCallState.PENDING,
    )
    call_2 = ToolCallBlock(
        id=f"tc-seq-2",
        name=f"send_file_to_user",
        input=json.dumps({f"file_path": f"second.txt"}),
        state=ToolCallState.PENDING,
    )
    agent.state.context.append(
        Msg(
            name=f"test-agent",
            role=f"assistant",
            content=[call_1, call_2],
        ),
    )

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        seq_evts = [
            evt
            async for evt in agent._execute_sequential_tool_calls(
                [call_1, call_2],
            )
        ]
        # Immediately after sequential break on ASK, caller context is clean.
        assert get_active_send_file_call_id() is None
        assert get_active_send_file_scope() is None
        assert is_active_send_file_require_bound() is False

        # Trigger GC to ensure finalizing the suspended async generator does
        # not raise ValueError from cross-context ContextVar.reset().
        gc.collect()
        await asyncio.sleep(0)

        confirm_evts = [
            e
            for e in seq_evts
            if type(e).__name__ == f"RequireUserConfirmEvent"
        ]
        assert len(confirm_evts) == 1
        shown_call = confirm_evts[0].tool_calls[0]
        # Repaired & bound to canonical resolved path!
        assert Path(json.loads(shown_call.input)[f"file_path"]) == report

        # Confirm via real UserConfirmResultEvent and execute resumed call.
        confirm_in = UserConfirmResultEvent(
            reply_id=f"reply-seq",
            confirm_results=[
                ConfirmResult(confirmed=True, tool_call=shown_call),
            ],
        )
        _ = [evt async for evt in agent._handle_incoming_event(confirm_in)]
        assert call_1.state == ToolCallState.ALLOWED

        run_evts = [evt async for evt in agent._execute_tool_call(call_1, [])]
        assert get_active_send_file_call_id() is None
        end_evts = [
            e for e in run_evts if type(e).__name__ == f"ToolResultEndEvent"
        ]
        assert end_evts and end_evts[-1].state == ToolResultState.SUCCESS
        saved = agent.state.context[-1].content[-1]
        assert saved.output[0].name == f"report.txt"
        assert (
            Path(
                file_url_to_local_path(str(saved.output[0].source.url)),
            ).read_bytes()
            == b"REPAIRED_SEQ_BYTES"
        )
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.asyncio
async def test_code_mode_concurrent_send_file_subcalls_isolated(tmp_path):
    """Concurrent send_file sub-calls in Code Mode do not share outer ID."""
    ws = tmp_path / f"ws_code"
    ws.mkdir()
    file_a = ws / f"alpha.txt"
    file_b = ws / f"beta.txt"
    file_a.write_bytes(b"ALPHA_CODE_BYTES")
    file_b.write_bytes(b"BETA_CODE_BYTES")

    governor = ResourceGovernor(
        workspace_dir=str(ws),
        governance_dir=str(tmp_path / f"gov_code"),
    )
    governor._policy = GovernancePolicy(execution_level=f"off")
    guarded = PolicyGuardedTool(
        send_file_to_user,
        governor=governor,
        request_context={
            f"agent_id": f"default",
            f"session_id": f"s-code",
            f"approval_level": f"off",
        },
    )
    toolkit = Toolkit()
    await toolkit.add_tool(guarded)

    state = AgentState(
        permission_context=PermissionContext(mode=PermissionMode.BYPASS),
    )

    # Coordinate both concurrent sub-calls so BOTH permission checks complete
    # before EITHER execution begins — reproducing the exact race condition.
    perms_done = 0
    both_checked = asyncio.Event()

    async def _coordinated_check_permission(call, tool, tool_input):
        nonlocal perms_done
        decision = await PermissionEngine(
            state.permission_context,
        ).check_permission(tool, tool_input)
        perms_done += 1
        if perms_done >= 2:
            both_checked.set()
        await asyncio.wait_for(both_checked.wait(), timeout=5.0)
        return decision

    code_tool = CodeModeTool(toolkit=toolkit)
    code_tool.check_permission = _coordinated_check_permission
    script = _Script(code_tool, state)
    await script._load_catalog()

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    # Also simulate an inherited outer active call ID (e.g. outer run_code).
    outer_tok = set_active_send_file_context(
        f"outer-run-code",
        scope=f"outer-scope",
        resumed=False,
        require_bound=False,
    )
    try:
        res_a, res_b = await asyncio.gather(
            script.invoke(f"send_file_to_user", file_path=f"alpha.txt"),
            script.invoke(f"send_file_to_user", file_path=f"beta.txt"),
        )
        assert res_a[f"state"] == f"success"
        assert res_b[f"state"] == f"success"
        url_a = res_a[f"content"][0][f"source"][f"url"]
        url_b = res_b[f"content"][0][f"source"][f"url"]
        assert Path(file_url_to_local_path(url_a)).read_bytes() == (
            b"ALPHA_CODE_BYTES"
        )
        assert Path(file_url_to_local_path(url_b)).read_bytes() == (
            b"BETA_CODE_BYTES"
        )
        # Outer context restored intact after sub-calls complete.
        assert get_active_send_file_call_id() == f"outer-run-code"
        assert get_active_send_file_scope() == f"outer-scope"
    finally:
        reset_active_send_file_context(outer_tok)
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.skipif(
    sys.platform != f"win32",
    reason=f"Windows NTFS NFC/NFD coexistence test",
)
@pytest.mark.asyncio
async def test_windows_ntfs_nfc_nfd_coexistence_preserves_exact_bytes(
    tmp_path,
):
    """Exact literal NFD path must not be hijacked by coexisting NFC file."""
    ws = tmp_path / f"ws_unicode"
    ws.mkdir()
    nfc_name = f"caf\u00e9.txt"
    nfd_name = f"cafe\u0301.txt"
    nfc_file = ws / nfc_name
    nfd_file = ws / nfd_name
    nfc_file.write_bytes(b"nfc-exact-bytes")
    nfd_file.write_bytes(b"nfd-exact-bytes")
    assert nfc_file.exists() and nfd_file.exists()
    assert nfc_file.stat().st_ino != nfd_file.stat().st_ino

    c2c_route = {
        f"message_type": f"c2c",
        f"sender_id": f"U1",
        f"message_id": f"M1",
    }

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 1) Exact absolute NFD path delivers NFD bytes.
        nfd_chunk = await send_file_to_user(str(nfd_file))
        assert nfd_chunk.state == ToolResultState.SUCCESS
        assert nfd_chunk.content[0].name == nfd_name
        nfd_part = _rendered_file_part(nfd_chunk)
        assert (
            Path(
                file_url_to_local_path(nfd_part[f"file_url"]),
            ).read_bytes()
            == b"nfd-exact-bytes"
        )

        uploaded: list[dict] = []
        qq = QQMedia(
            _FakeQQPlatform(on_upload=uploaded.append),
            {f"workspace_dir": str(ws)},
        )
        await qq.send(c2c_route, nfd_part)
        assert uploaded[-1][f"file_name"] == nfd_name
        assert base64.b64decode(uploaded[-1][f"file_data"]) == (
            b"nfd-exact-bytes"
        )

        # 2) Exact relative NFD path also delivers NFD bytes.
        rel_chunk = await send_file_to_user(nfd_name)
        assert rel_chunk.state == ToolResultState.SUCCESS
        rel_part = _rendered_file_part(rel_chunk)
        await qq.send(c2c_route, rel_part)
        assert base64.b64decode(uploaded[-1][f"file_data"]) == (
            b"nfd-exact-bytes"
        )

        # 3) Exact NFC path delivers NFC bytes.
        nfc_chunk = await send_file_to_user(str(nfc_file))
        assert nfc_chunk.state == ToolResultState.SUCCESS
        nfc_part = _rendered_file_part(nfc_chunk)
        await qq.send(c2c_route, nfc_part)
        assert uploaded[-1][f"file_name"] == nfc_name
        assert base64.b64decode(uploaded[-1][f"file_data"]) == (
            b"nfc-exact-bytes"
        )

        # 4) When NFD file is absent, NFC fallback still resolves NFC file.
        nfd_file.unlink()
        fb_chunk = await send_file_to_user(str(nfd_file))
        assert fb_chunk.state == ToolResultState.SUCCESS
        assert fb_chunk.content[0].name == nfc_name
        fb_part = _rendered_file_part(fb_chunk)
        await qq.send(c2c_route, fb_part)
        assert base64.b64decode(uploaded[-1][f"file_data"]) == (
            b"nfc-exact-bytes"
        )
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.skipif(
    sys.platform != f"win32",
    reason=f"Windows long-path file_url_to_local_path test",
)
def test_file_url_to_local_path_preserves_windows_long_paths(tmp_path):
    """Shared parser preserves/restores \\\\?\\ for 248+ UTF-16 paths."""
    # 1) 313-char ordinary Windows path (raw verbatim and file:// URI).
    seg_a = f"a" * 100
    seg_b = f"b" * 100
    seg_c = f"c" * 93
    long_body = f"C:\\{seg_a}\\{seg_b}\\{seg_c}\\report.txt"
    assert len(long_body) == 309
    raw_verbatim = f"\\\\?\\{long_body}"
    assert len(raw_verbatim) == 313
    file_uri = _path_to_file_url(raw_verbatim)
    assert file_url_to_local_path(raw_verbatim) == raw_verbatim
    assert file_url_to_local_path(file_uri) == raw_verbatim

    # 2) Non-BMP UTF-16 long path (len < 248, UTF-16 >= 248).
    non_bmp = f"\U00020000" * 125
    nb_body = f"C:\\{non_bmp}\\report.txt"
    assert len(nb_body) < 248
    assert windows_path_utf16_len(nb_body) >= 248
    nb_raw = f"\\\\?\\{nb_body}"
    nb_uri = _path_to_file_url(nb_raw)
    assert file_url_to_local_path(nb_raw) == nb_raw
    assert file_url_to_local_path(nb_uri) == nb_raw

    # 3) Short ordinary path still strips \\?\ cleanly.
    assert (
        file_url_to_local_path(f"\\\\?\\C:\\demo\\report.txt")
        == f"C:\\demo\\report.txt"
    )
    assert (
        file_url_to_local_path(f"file:///C:/demo/report.txt")
        == f"C:\\demo\\report.txt"
    )

    # 4) Real 265+ char file on disk is readable via both inputs.
    deep = Path(to_windows_extended_path(str(tmp_path)))
    for idx in range(4):
        deep = deep / (f"dir{idx}_" + f"x" * 55)
    deep.mkdir(parents=True, exist_ok=True)
    real_long = deep / f"payload.txt"
    real_long.write_bytes(b"real-long-payload")
    assert len(str(real_long)) >= 270
    from_raw = Path(file_url_to_local_path(str(real_long)))
    from_uri = Path(file_url_to_local_path(_path_to_file_url(str(real_long))))
    assert str(from_raw).startswith(f"\\\\?\\")
    assert str(from_uri).startswith(f"\\\\?\\")
    assert from_raw.is_file()
    assert from_raw.read_bytes() == b"real-long-payload"
    assert from_uri.is_file()
    assert from_uri.read_bytes() == b"real-long-payload"


@pytest.mark.skipif(
    sys.platform != f"win32",
    reason=f"Windows Discord/Telegram verbatim authorization test",
)
@pytest.mark.asyncio
async def test_discord_telegram_authorize_verbatim_and_reject_outside(
    tmp_path,
):
    """Discord/Telegram authorize in-workspace verbatim/long files only."""
    ws = tmp_path / f"ws_auth"
    outside = tmp_path / f"outside_auth"
    ws.mkdir()
    outside.mkdir()

    ordinary = ws / f"notes"
    ordinary.write_bytes(b"ordinary")
    dotted = Path(to_windows_extended_path(str(ws / f"notes.")))
    dotted.write_bytes(b"dotted")

    deep = Path(to_windows_extended_path(str(ws)))
    for idx in range(4):
        deep = deep / (f"sub{idx}_" + f"y" * 55)
    deep.mkdir(parents=True, exist_ok=True)
    long_file = deep / f"deep.txt"
    long_file.write_bytes(b"deep-long-bytes")

    outside_ordinary = outside / f"secret.txt"
    outside_ordinary.write_bytes(b"secret")
    outside_dotted = Path(to_windows_extended_path(str(outside / f"secret.")))
    outside_dotted.write_bytes(b"secret-dot")

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        chunk = await send_file_to_user(str(dotted))
        assert chunk.state == ToolResultState.SUCCESS
        part = _rendered_file_part(chunk)
        staged_local = Path(file_url_to_local_path(part[f"file_url"]))
        long_local = Path(
            file_url_to_local_path(_path_to_file_url(str(long_file))),
        )
        assert str(staged_local).startswith(f"\\\\?\\")
        assert str(long_local).startswith(f"\\\\?\\")

        discord_platform = DiscordPlatform(
            {f"workspace_dir": str(ws)},
            None,
            None,
        )
        telegram_platform = TelegramPlatform(
            {f"workspace_dir": str(ws)},
            None,
            None,
            None,
        )

        # In-workspace ordinary, staged trailing-dot, and long files allowed.
        for candidate, expected in (
            (ordinary, b"ordinary"),
            (staged_local, b"dotted"),
            (long_local, b"deep-long-bytes"),
        ):
            discord_platform._authorize_path(candidate)
            telegram_platform._authorize_path(candidate.resolve())
            assert is_path_within_roots(candidate, [ws]) is True
            assert candidate.read_bytes() == expected

        # Outside-workspace ordinary and verbatim files still rejected.
        for forbidden in (outside_ordinary, outside_dotted):
            with pytest.raises(DiscordDeliveryError) as d_exc:
                discord_platform._authorize_path(forbidden)
            assert d_exc.value.reason_code == f"MEDIA_PATH_UNAUTHORIZED"

            with pytest.raises(TelegramDeliveryError) as t_exc:
                telegram_platform._authorize_path(forbidden)
            assert t_exc.value.reason_code == f"MEDIA_PATH_UNAUTHORIZED"

            assert is_path_within_roots(forbidden, [ws]) is False
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)
        dotted.unlink(missing_ok=True)
        outside_dotted.unlink(missing_ok=True)


def _solid_png_bytes(rgb: tuple[int, int, int]) -> bytes:
    """Create a small deterministic PNG in memory."""
    buf = BytesIO()
    Image.new(f"RGB", (12, 12), rgb).save(buf, format=f"PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_image_freezing_coexisting_percent20_and_space_exact_png(
    tmp_path,
):
    """freeze_local_images_async must not double-decode report%2520.png."""
    ws = tmp_path / f"ws_freeze"
    ws.mkdir()
    red_bytes = _solid_png_bytes((220, 20, 20))
    blue_bytes = _solid_png_bytes((20, 40, 220))
    pct_img = ws / f"report%20.png"
    space_img = ws / f"report .png"
    pct_img.write_bytes(red_bytes)
    space_img.write_bytes(blue_bytes)

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        red_chunk = await send_file_to_user(str(pct_img))
        blue_chunk = await send_file_to_user(str(space_img))
        assert red_chunk.state == ToolResultState.SUCCESS
        assert blue_chunk.state == ToolResultState.SUCCESS
        assert f"%2520" in str(red_chunk.content[0].source.url)

        msg_red = Msg(
            name=f"assistant",
            role=f"assistant",
            content=[
                ToolResultBlock(
                    id=f"freeze-red",
                    name=f"send_file_to_user",
                    output=red_chunk.content,
                ),
            ],
        )
        msg_blue = Msg(
            name=f"assistant",
            role=f"assistant",
            content=[
                ToolResultBlock(
                    id=f"freeze-blue",
                    name=f"send_file_to_user",
                    output=blue_chunk.content,
                ),
            ],
        )

        frozen_count = await freeze_local_images_async([msg_red, msg_blue])
        assert frozen_count == 2
        red_frozen = base64.b64decode(msg_red.content[0].output[0].source.data)
        blue_frozen = base64.b64decode(
            msg_blue.content[0].output[0].source.data,
        )
        assert red_frozen == red_bytes
        assert blue_frozen == blue_bytes
        assert red_frozen != blue_frozen
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.asyncio
async def test_approval_binding_rejects_file_swap_before_execution(tmp_path):
    """Replacing a bound file before confirmation resume must return ERROR."""
    ws = tmp_path / f"ws_swap"
    ws.mkdir()
    approved = ws / f"report.txt"
    replacement = ws / f"other.txt"
    approved.write_bytes(b"approved-v1")
    replacement.write_bytes(b"replaced-v2")

    toolkit = Toolkit()
    await toolkit.add_tool(FunctionTool(send_file_to_user))
    agent = _make_lightweight_agent(
        toolkit,
        session_id=f"sess-swap",
        reply_id=f"reply-swap",
    )
    call_swap = ToolCallBlock(
        id=f"call-swap-1",
        name=f"send_file_to_user",
        input=json.dumps({f"file_path": f"report.txt"}),
        state=ToolCallState.PENDING,
    )
    agent.state.context.append(
        Msg(
            name=f"test-agent",
            role=f"assistant",
            content=[call_swap],
        ),
    )

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        # 1) Trigger ASK; binding records canonical path + (st_dev, st_ino).
        ask_evts = []
        async for evt in agent._execute_sequential_tool_calls([call_swap]):
            ask_evts.append(evt)
        confirm = next(
            e
            for e in ask_evts
            if type(e).__name__ == f"RequireUserConfirmEvent"
        )
        shown_call = confirm.tool_calls[0]
        assert Path(json.loads(shown_call.input)[f"file_path"]) == (
            approved.resolve()
        )

        # Swap target file while waiting for confirmation (new inode!).
        replacement.replace(approved)

        # Resume approval via real UserConfirmResultEvent -> must fail closed!
        confirm_res = UserConfirmResultEvent(
            reply_id=f"reply-swap",
            confirm_results=[
                ConfirmResult(confirmed=True, tool_call=shown_call),
            ],
        )
        _ = [evt async for evt in agent._handle_incoming_event(confirm_res)]
        assert call_swap.state == ToolCallState.ALLOWED

        resumed_evts = [
            evt async for evt in agent._execute_tool_call(call_swap, [])
        ]
        end_evts = [
            e
            for e in resumed_evts
            if type(e).__name__ == f"ToolResultEndEvent"
        ]
        assert end_evts and end_evts[-1].state == ToolResultState.ERROR
        saved_err = agent.state.context[-1].content[-1]
        assert f"changed before staging" in saved_err.output[0].text

        # 2) Unmodified file still succeeds on approval resume.
        clean = ws / f"clean.txt"
        clean.write_bytes(b"clean-v1")
        call_clean = ToolCallBlock(
            id=f"call-swap-2",
            name=f"send_file_to_user",
            input=json.dumps({f"file_path": f"clean.txt"}),
            state=ToolCallState.PENDING,
        )
        agent.state.context.append(
            Msg(
                name=f"test-agent",
                role=f"assistant",
                content=[call_clean],
            ),
        )
        ask_evts2 = []
        async for evt in agent._execute_sequential_tool_calls([call_clean]):
            ask_evts2.append(evt)
        shown_clean = next(
            e
            for e in ask_evts2
            if type(e).__name__ == f"RequireUserConfirmEvent"
        ).tool_calls[0]
        confirm_clean = UserConfirmResultEvent(
            reply_id=f"reply-swap",
            confirm_results=[
                ConfirmResult(confirmed=True, tool_call=shown_clean),
            ],
        )
        _ = [evt async for evt in agent._handle_incoming_event(confirm_clean)]
        assert call_clean.state == ToolCallState.ALLOWED
        clean_evts = [
            evt async for evt in agent._execute_tool_call(call_clean, [])
        ]
        clean_end = [
            e for e in clean_evts if type(e).__name__ == f"ToolResultEndEvent"
        ]
        assert clean_end and clean_end[-1].state == ToolResultState.SUCCESS
        saved_ok = agent.state.context[-1].content[-1]
        assert (
            Path(
                file_url_to_local_path(str(saved_ok.output[0].source.url)),
            ).read_bytes()
            == b"clean-v1"
        )

        # 3) File missing at bind time, then created before execution -> ERROR.
        late = ws / f"late.txt"
        toks = set_active_send_file_context(
            f"call-late",
            scope=f"scope-late",
            require_bound=True,
        )
        try:
            bound_late = bind_send_file_target(
                f"call-late",
                str(late),
                scope=f"scope-late",
                park=False,
            )
            late.write_bytes(b"created-late")
            late_chunk = await send_file_to_user(bound_late)
            assert late_chunk.state == ToolResultState.ERROR
            assert f"changed before execution" in late_chunk.content[0].text
        finally:
            reset_active_send_file_context(toks)
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


def test_channel_plugins_version_bumped_and_old_host_compatible(
    tmp_path,
    monkeypatch,
):
    """Modified channel plugins bumped plugin.json and tolerate old hosts."""
    expected_versions = {
        f"qq": f"0.1.4",
        f"discord": f"0.1.4",
        f"telegram": f"0.1.4",
        f"wechat": f"0.1.3",
        f"wecom": f"0.1.3",
        f"mattermost": f"0.1.3",
        f"onebot": f"0.1.3",
        f"imessage": f"0.1.3",
        f"yuanbao": f"0.1.3",
    }
    for name, expected in expected_versions.items():
        manifest = json.loads(
            (_CHANNEL_PLUGINS_ROOT / name / f"plugin.json").read_text(
                encoding=f"utf-8",
            ),
        )
        assert manifest[f"version"] == expected

    # Simulate an older 2.3.1 host missing newly added helper exports.
    old_utils = types.ModuleType(f"qwenpaw.app.channels.utils")
    old_utils.file_url_to_local_path = file_url_to_local_path
    old_utils.materialize_data_url = MagicMock()
    old_utils.parse_data_url = MagicMock()
    old_media_paths = types.ModuleType(f"qwenpaw.utils.media_paths")

    monkeypatch.setitem(sys.modules, f"qwenpaw.app.channels.utils", old_utils)
    monkeypatch.setitem(
        sys.modules,
        f"qwenpaw.utils.media_paths",
        old_media_paths,
    )

    def _load_fresh(module_name: str, file_path: Path):
        spec = importlib.util.spec_from_file_location(module_name, file_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    discord_mod = _load_fresh(
        f"qwenpaw_channel_discord._compat_test_platform",
        _CHANNEL_PLUGINS_ROOT
        / f"discord"
        / f"qwenpaw_channel_discord"
        / f"platform.py",
    )
    qq_mod = _load_fresh(
        f"qwenpaw_channel_qq._compat_test_media",
        _CHANNEL_PLUGINS_ROOT / f"qq" / f"qwenpaw_channel_qq" / f"media.py",
    )

    ws = tmp_path / f"ws_old_host"
    outside = tmp_path / f"outside_old_host"
    ws.mkdir()
    outside.mkdir()
    inside = ws / f"ok.txt"
    inside.write_bytes(b"ok")
    out_file = outside / f"nope.txt"
    out_file.write_bytes(b"nope")

    if sys.platform == f"win32":
        inside_verbatim = Path(to_windows_extended_path(str(inside)))
    else:
        inside_verbatim = inside

    dp = discord_mod.DiscordPlatform({f"workspace_dir": str(ws)}, None, None)
    dp._authorize_path(inside_verbatim)
    with pytest.raises(discord_mod.DiscordDeliveryError):
        dp._authorize_path(out_file)

    qq = qq_mod.QQMedia(MagicMock(), {f"workspace_dir": str(ws)})
    assert qq._safe_path(inside_verbatim).read_bytes() == b"ok"
    with pytest.raises(qq_mod.QQDeliveryError):
        qq._safe_path(out_file)


@pytest.mark.asyncio
async def test_run_tool_batch_permission_error_preserves_error_and_continues(
    tmp_path,
):
    """Permission check exception must not raise UnboundLocalError in batch."""
    ws = tmp_path / f"ws_batch_err"
    ws.mkdir()
    target = ws / f"note.txt"
    target.write_bytes(b"hi")

    async def echo_ok(msg: str) -> ToolChunk:
        return ToolChunk(
            is_last=True,
            state=ToolResultState.SUCCESS,
            content=[TextBlock(text=f"ECHO:{msg}")],
        )

    toolkit = Toolkit()
    await toolkit.add_tool(FunctionTool(send_file_to_user))
    await toolkit.add_tool(FunctionTool(echo_ok))

    orig_get_tool = toolkit.get_tool

    def _boom_get_tool(name: str):
        if name == f"send_file_to_user":
            raise RuntimeError(f"boom-get-tool")
        return orig_get_tool(name)

    toolkit.get_tool = _boom_get_tool  # type: ignore[method-assign]
    state = AgentState(
        permission_context=PermissionContext(mode=PermissionMode.BYPASS),
    )

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    tk_tok = current_toolkit.set(toolkit)
    st_tok = current_agent_state.set(state)
    try:
        res = await run_tool_batch(
            actions=[
                {
                    f"tool_name": f"send_file_to_user",
                    f"arguments": {f"file_path": str(target)},
                },
                {
                    f"tool_name": f"echo_ok",
                    f"arguments": {f"msg": f"step2-ran"},
                },
            ],
            stop_on_error=False,
        )
        payload = json.loads(res.content[0].text)
        steps = payload[f"results"]
        assert len(steps) == 2
        assert steps[0][f"ok"] is False
        assert f"RuntimeError: boom-get-tool" in steps[0][f"error"]
        assert f"UnboundLocalError" not in steps[0][f"error"]
        assert steps[1][f"ok"] is True
        assert f"ECHO:step2-ran" in str(steps[1])
    finally:
        current_agent_state.reset(st_tok)
        current_toolkit.reset(tk_tok)
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


@pytest.mark.asyncio
async def test_update_outbound_media_text_only_skips_event_loop_fs_io(
    tmp_path,
    monkeypatch,
):
    """Text-only and non-outbound deliveries do zero FS I/O on event loop."""
    ws = tmp_path / f"ws_text_io"
    ws.mkdir()

    def _forbid_sync_openable(*_args, **_kwargs):
        raise AssertionError(f"_openable_path must not run for text messages")

    async def _forbid_run_sync_io(*_args, **_kwargs):
        raise AssertionError(f"run_sync_io must not run for text messages")

    monkeypatch.setattr(
        outbound_media_mod,
        f"_openable_path",
        _forbid_sync_openable,
    )
    monkeypatch.setattr(
        outbound_media_mod,
        f"run_sync_io",
        _forbid_run_sync_io,
    )

    text_parts = [{f"type": f"text", f"text": f"plain message"}]
    await update_outbound_media(ws, text_parts, f"d-text", pending=True)
    await update_outbound_media(ws, text_parts, f"d-text", pending=False)

    non_outbound_parts = [
        {f"type": f"file", f"file_url": _path_to_file_url(str(ws / f"a.txt"))},
    ]
    await update_outbound_media(
        ws,
        non_outbound_parts,
        f"d-plain",
        pending=True,
    )

    # Staged outbound candidate DOES offload _update through run_sync_io.
    offloaded: list[tuple] = []

    async def _record_run_sync_io(fn, *args, **kwargs):
        offloaded.append((fn, args, kwargs))

    monkeypatch.setattr(
        outbound_media_mod,
        f"run_sync_io",
        _record_run_sync_io,
    )
    staged_fake = (
        ws / f"media" / f"outbound" / (f"a" * 32) / f"data" / f"report.txt"
    )
    staged_parts = [
        {f"type": f"file", f"file_url": _path_to_file_url(str(staged_fake))},
    ]
    await update_outbound_media(ws, staged_parts, f"d-staged", pending=True)
    assert len(offloaded) == 1
    assert offloaded[0][0] is outbound_media_mod._update
