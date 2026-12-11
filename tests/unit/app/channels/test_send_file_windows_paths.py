# -*- coding: utf-8 -*-
"""End-to-end and unit tests for Issue #9100 Windows verbatim media paths.

Covers:
- Legacy ``\\\\?\\`` workspace/media configs through ``send_file_to_user`` ->
  ``URLSource`` -> ``IsolatedChannelProxy`` -> QQ ``c2c`` upload body.
- Outbound ``pending`` pin lifecycle across confirmed success, definite
  failure without side effects, and unknown IPC outcomes.
- Real 265+ char Windows long workspaces (QQ auth + SQLite chat storage),
  short-root long-filename staging/cleanup, and simulated
  ``LongPathsEnabled=0``.
- Unambiguous ``report%20.png`` vs ``report .png`` round-trip across
  ``send_file_to_user``, ``_compat/message.py``, ``message_processing.py``,
  ``freeze_local_images_async``, and full ``formatter.format()`` with real
  ``tool_result.output`` history.
- Legacy persisted ``file:///?/C:/...`` history recovery vs deleted files.
- Strict literal-path ``send_file_to_user`` error states, NTFS trailing-dot /
  NFC-vs-NFD exact bytes, QQ old-host fallback, and zero event-loop FS I/O
  for text-only deliveries.
"""

from __future__ import annotations

import base64
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import threading
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

from PIL import Image

from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import (
    DataBlock,
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultState,
    URLSource,
)
import pytest

from qwenpaw._compat.message import _ensure_url_scheme, msg_from_dict
from qwenpaw.agents import model_factory as mf
from qwenpaw.agents.tools import send_file
from qwenpaw.agents.tools.file_io import _path_to_file_url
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
from qwenpaw.app.channels.utils import file_url_to_local_path
from qwenpaw.app.chats.event_store import ConversationEventStore
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo.json_repo import JsonChatRepository
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.utils import _abspath_from_url, _is_local_file_url
from qwenpaw.channel_protocol.descriptor import Entrypoint
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.config.context import (
    current_project_dir,
    current_project_dirs,
    current_workspace_dir,
)
from qwenpaw.config.utils import _normalize_working_dir_bound_paths
from qwenpaw.constant import _normalize_resolved_path
from qwenpaw.plugins import registry as plugin_registry_mod
from qwenpaw.utils import outbound_media as outbound_media_mod
from qwenpaw.utils.media_paths import (
    to_windows_extended_path,
    windows_path_utf16_len,
)
from qwenpaw.utils.outbound_media import (
    cleanup_outbound_media,
    update_outbound_media,
)

_QQ_PLUGIN_DIR = (
    Path(__file__).resolve().parents[4] / f"plugins" / f"channel" / f"qq"
)
if str(_QQ_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_QQ_PLUGIN_DIR))

from qwenpaw_channel_qq.errors import QQDeliveryError  # noqa: E402
from qwenpaw_channel_qq.media import QQMedia  # noqa: E402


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


@pytest.mark.asyncio
async def test_legacy_outbound_staging_dir_history_recovery_and_fallback(
    tmp_path,
    caplog,
):
    """History URLs truncated to outbound <id>/data recover via .state.json."""
    ws = tmp_path / f"ws_stage_dir"
    outside = tmp_path / f"outside_stage_dir"
    ws.mkdir()
    outside.mkdir()
    img_bytes = _solid_png_bytes((30, 180, 90))
    outside_img = outside / f"截图-规划.png"
    outside_img.write_bytes(img_bytes)

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        chunk = await send_file_to_user(str(outside_img))
        assert chunk.state == ToolResultState.SUCCESS
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)

    staged_file = Path(
        file_url_to_local_path(str(chunk.content[0].source.url)),
    )
    data_dir = staged_file.parent
    entry_dir = data_dir.parent
    state_file = entry_dir / f".state.json"
    assert staged_file.is_file() and state_file.is_file()

    formatter_cls = mf._create_file_block_support_formatter(
        OpenAIChatFormatter,
    )
    formatter = formatter_cls()

    def _build_history(url: str) -> list[Msg]:
        return [
            Msg(name=f"user", role=f"user", content=[TextBlock(text=f"hi")]),
            Msg(
                name=f"assistant",
                role=f"assistant",
                content=[
                    ToolCallBlock(
                        id=f"c-dir",
                        name=f"send_file_to_user",
                        input=f"{{}}",
                    ),
                    ToolResultBlock(
                        id=f"c-dir",
                        name=f"send_file_to_user",
                        output=[
                            DataBlock(
                                source=URLSource(
                                    url=url,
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

    def _extract_png_bytes(wire: list[dict]) -> list[bytes]:
        out: list[bytes] = []
        for msg in wire:
            content = msg.get(f"content")
            if isinstance(content, list):
                for item in content:
                    if (
                        isinstance(item, dict)
                        and item.get(f"type") == f"image_url"
                    ):
                        out.append(
                            base64.b64decode(
                                item[f"image_url"][f"url"].split(f",", 1)[1],
                            ),
                        )
        return out

    dir_urls = [
        _path_to_file_url(str(data_dir)),
        _path_to_file_url(str(entry_dir)),
    ]
    if os.name == f"nt":
        posix_data_dir = str(data_dir.resolve()).replace(f"\\", f"/")
        corrupted_dir_url = str(
            URLSource(
                url=f"file://?/{posix_data_dir}",
                media_type=f"image/png",
            ).url,
        )
        assert corrupted_dir_url.startswith(f"file:///?/")
        dir_urls.append(corrupted_dir_url)

    # 1) Valid staged directory URLs recover exact image bytes without warning.
    for url in dir_urls:
        caplog.clear()
        with caplog.at_level(f"WARNING"):
            wire_ok = await formatter.format(_build_history(url))
        assert f"Media file no longer exists" not in caplog.text
        assert _extract_png_bytes(wire_ok) == [img_bytes]

    # 2) Corrupt .state.json degrades cleanly to unavailable placeholder.
    saved_state = state_file.read_text(encoding=f"utf-8")
    state_file.write_text(f"{{not-valid-json", encoding=f"utf-8")
    caplog.clear()
    with caplog.at_level(f"WARNING"):
        wire_bad_state = await formatter.format(_build_history(dir_urls[0]))
    assert f"Media file no longer exists" in caplog.text
    assert any(
        f"[Image unavailable — file deleted from disk]"
        in json.dumps(msg, ensure_ascii=False)
        for msg in wire_bad_state
    )

    # 3) Deleted payload inside intact data/ dir degrades to placeholder.
    state_file.write_text(saved_state, encoding=f"utf-8")
    staged_file.unlink()
    caplog.clear()
    with caplog.at_level(f"WARNING"):
        wire_deleted = await formatter.format(_build_history(dir_urls[0]))
    assert f"Media file no longer exists" in caplog.text
    assert any(
        f"[Image unavailable — file deleted from disk]"
        in json.dumps(msg, ensure_ascii=False)
        for msg in wire_deleted
    )

    # 4) Ordinary non-staging directory is never recovered.
    fake_entry = ws / f"other" / (f"a" * 32)
    fake_data = fake_entry / f"data"
    fake_data.mkdir(parents=True)
    (fake_entry / f".state.json").write_text(saved_state, encoding=f"utf-8")
    (fake_data / f"截图-规划.png").write_bytes(img_bytes)
    caplog.clear()
    with caplog.at_level(f"WARNING"):
        wire_fake = await formatter.format(
            _build_history(_path_to_file_url(str(fake_data))),
        )
    assert f"Media file no longer exists" in caplog.text
    assert _extract_png_bytes(wire_fake) == []


@pytest.mark.asyncio
async def test_agent_order_freeze_then_format_recovers_outbound_staging_dir(
    tmp_path,
):
    """Agent order (freeze -> format) recovers legacy staged dir images."""
    ws = tmp_path / f"ws_agent_dir"
    outside = tmp_path / f"outside_agent_dir"
    ws.mkdir()
    outside.mkdir()
    img_bytes = _solid_png_bytes((190, 60, 140))
    outside_img = outside / f"截图-规划.png"
    outside_img.write_bytes(img_bytes)

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        chunk = await send_file_to_user(str(outside_img))
        assert chunk.state == ToolResultState.SUCCESS
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)

    staged_file = Path(
        file_url_to_local_path(str(chunk.content[0].source.url)),
    )
    data_dir = staged_file.parent
    entry_dir = data_dir.parent
    state_file = entry_dir / f".state.json"

    formatter_cls = mf._create_file_block_support_formatter(
        OpenAIChatFormatter,
    )
    formatter = formatter_cls()

    def _build_history(url: str) -> list[Msg]:
        return [
            Msg(name=f"user", role=f"user", content=[TextBlock(text=f"hi")]),
            Msg(
                name=f"assistant",
                role=f"assistant",
                content=[
                    ToolCallBlock(
                        id=f"c-agent-dir",
                        name=f"send_file_to_user",
                        input=f"{{}}",
                    ),
                    ToolResultBlock(
                        id=f"c-agent-dir",
                        name=f"send_file_to_user",
                        output=[
                            DataBlock(
                                source=URLSource(
                                    url=url,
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

    def _extract_png_bytes(wire: list[dict]) -> list[bytes]:
        out: list[bytes] = []
        for msg in wire:
            content = msg.get(f"content")
            if isinstance(content, list):
                for item in content:
                    if (
                        isinstance(item, dict)
                        and item.get(f"type") == f"image_url"
                    ):
                        out.append(
                            base64.b64decode(
                                item[f"image_url"][f"url"].split(f",", 1)[1],
                            ),
                        )
        return out

    dir_urls = [
        _path_to_file_url(str(data_dir)),
        _path_to_file_url(str(entry_dir)),
    ]
    if os.name == f"nt":
        posix_data_dir = str(data_dir.resolve()).replace(f"\\", f"/")
        corrupted_dir_url = str(
            URLSource(
                url=f"file://?/{posix_data_dir}",
                media_type=f"image/png",
            ).url,
        )
        dir_urls.append(corrupted_dir_url)

    # 1) Intact staged directory: freeze_local_images_async freezes exact PNG
    # bytes (never replaced with text), and formatter.format() emits them.
    for url in dir_urls:
        history = _build_history(url)
        frozen_count = await freeze_local_images_async(history)
        assert frozen_count == 1
        frozen_block = history[1].content[1].output[0]
        assert isinstance(frozen_block, DataBlock)
        assert base64.b64decode(frozen_block.source.data) == img_bytes
        wire = await formatter.format(history)
        assert _extract_png_bytes(wire) == [img_bytes]

    # 2) Corrupt .state.json degrades cleanly to unavailable text block.
    saved_state = state_file.read_text(encoding=f"utf-8")
    state_file.write_text(f"{{corrupt", encoding=f"utf-8")
    bad_history = _build_history(dir_urls[0])
    await freeze_local_images_async(bad_history)
    assert isinstance(bad_history[1].content[1].output[0], TextBlock)
    assert f"Image unavailable" in bad_history[1].content[1].output[0].text
    assert _extract_png_bytes(await formatter.format(bad_history)) == []

    # 3) Deleted payload inside data/ dir also degrades to unavailable text.
    state_file.write_text(saved_state, encoding=f"utf-8")
    staged_file.unlink()
    gone_history = _build_history(dir_urls[0])
    await freeze_local_images_async(gone_history)
    assert isinstance(gone_history[1].content[1].output[0], TextBlock)
    assert f"Image unavailable" in gone_history[1].content[1].output[0].text
    assert _extract_png_bytes(await formatter.format(gone_history)) == []


@pytest.mark.asyncio
async def test_format_text_outbound_staging_dir_reads_state_once_off_loop(
    tmp_path,
    monkeypatch,
):
    """format() reads .state.json once in worker thread, never on loop."""
    ws = tmp_path / f"ws_text_stage"
    outside = tmp_path / f"outside_text_stage"
    ws.mkdir()
    outside.mkdir()
    outside_txt = outside / f"report.txt"
    outside_txt.write_text(f"hello staged text", encoding=f"utf-8")

    ws_tok = current_workspace_dir.set(ws)
    proj_tok = current_project_dir.set(None)
    projs_tok = current_project_dirs.set(None)
    try:
        chunk = await send_file_to_user(str(outside_txt))
        assert chunk.state == ToolResultState.SUCCESS
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)

    staged_file = Path(
        file_url_to_local_path(str(chunk.content[0].source.url)),
    )
    data_dir_url = _path_to_file_url(str(staged_file.parent))

    read_tids: list[int] = []
    orig_read_state = outbound_media_mod._read_state

    def _spy_read_state(directory: Path) -> dict:
        read_tids.append(threading.get_ident())
        return orig_read_state(directory)

    monkeypatch.setattr(outbound_media_mod, f"_read_state", _spy_read_state)

    formatter_cls = mf._create_file_block_support_formatter(
        OpenAIChatFormatter,
    )
    formatter = formatter_cls()
    history = [
        Msg(name=f"user", role=f"user", content=[TextBlock(text=f"hi")]),
        Msg(
            name=f"assistant",
            role=f"assistant",
            content=[
                ToolCallBlock(
                    id=f"c-txt-dir",
                    name=f"send_file_to_user",
                    input=f"{{}}",
                ),
                ToolResultBlock(
                    id=f"c-txt-dir",
                    name=f"send_file_to_user",
                    output=[
                        DataBlock(
                            source=URLSource(
                                url=data_dir_url,
                                media_type=f"text/plain",
                            ),
                            name=f"report.txt",
                        ),
                        TextBlock(text=f"File sent successfully."),
                    ],
                ),
            ],
        ),
    ]

    loop_tid = threading.get_ident()
    await formatter.format(history)
    assert len(read_tids) == 1
    assert loop_tid not in read_tids

    # Direct _fixup_media_list -> _rewrite_local_media_urls pipeline rewrites
    # the staging directory URL to .../report.txt with zero extra disk reads.
    read_tids.clear()
    block = DataBlock(
        source=URLSource(url=data_dir_url, media_type=f"text/plain"),
        name=f"report.txt",
    )
    resolved: dict[str, str] = {}
    mf._fixup_media_list(
        [block],
        rewrite_local_urls=False,
        resolved_local_paths=resolved,
    )
    assert len(read_tids) == 1
    mf._rewrite_local_media_urls([block], resolved_local_paths=resolved)
    assert len(read_tids) == 1
    assert str(block.source.url).endswith(f"/report.txt")


# ---------------------------------------------------------------------------
# send_file_to_user strict literal path & error states
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_file_immediate_errors_return_error_state(
    tmp_path,
    monkeypatch,
):
    """Missing file, encoded fallback, dir, invalid input, stage error."""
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

        # Strict literal path: percent-encoded input never falls back to a
        # different file on disk (prevents %69d_rsa / %20 mismatch).
        (tmp_path / f"id_rsa").write_bytes(b"secret")
        (tmp_path / f"report .txt").write_bytes(b"spaced")
        encoded_secret = await send_file_to_user(
            str(tmp_path / f"%69d_rsa"),
        )
        assert encoded_secret.state == ToolResultState.ERROR
        encoded_space = await send_file_to_user(
            str(tmp_path / f"report%20.txt"),
        )
        assert encoded_space.state == ToolResultState.ERROR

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
        assert (
            file_url_to_local_path(f"file://localhost/C:/demo/notes.png")
            == f"C:\\demo\\notes.png"
        )
        assert (
            file_url_to_local_path(
                f"file://LOCALHOST/C:/demo/report%2520.png",
            )
            == f"C:\\demo\\report%20.png"
        )
        assert file_url_to_local_path(f"file://localhost") is None

        # Explicit raw \\?\ long path preserves prefix; short raw \\?\ strips
        # prefix; ordinary long file:/// URI stays unprefixed for compat.
        seg = f"seg_" + (f"a" * 30)
        long_segs = f"\\".join(seg for _ in range(9))
        long_body = f"C:\\{long_segs}\\report.txt"
        assert windows_path_utf16_len(long_body) > 300
        explicit_long = f"\\\\?\\{long_body}"
        assert file_url_to_local_path(explicit_long) == explicit_long
        assert (
            file_url_to_local_path(f"\\\\?\\C:\\demo\\report.txt")
            == f"C:\\demo\\report.txt"
        )
        long_posix = long_body.replace(f"\\", f"/")
        long_uri = f"file:///{long_posix}"
        assert file_url_to_local_path(long_uri) == long_body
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
        assert (
            file_url_to_local_path(f"file://localhost/tmp/notes.png")
            == f"/tmp/notes.png"
        )
        assert (
            file_url_to_local_path(f"file://localhost/tmp/report%2520.png")
            == f"/tmp/report%20.png"
        )
        assert file_url_to_local_path(f"file://localhost") is None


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

        # 4) When NFD file is absent, strict literal lookup returns ERROR
        # rather than silently sending the coexisting NFC sibling.
        nfd_file.unlink()
        missing_nfd = await send_file_to_user(str(nfd_file))
        assert missing_nfd.state == ToolResultState.ERROR
    finally:
        current_project_dirs.reset(projs_tok)
        current_project_dir.reset(proj_tok)
        current_workspace_dir.reset(ws_tok)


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
async def test_image_freezing_localhost_file_url_matches_empty_host(tmp_path):
    """file://localhost/... freezes identical image bytes as file:///..."""
    ws = tmp_path / f"ws_freeze_localhost"
    ws.mkdir()
    notes_bytes = _solid_png_bytes((25, 160, 210))
    pct_bytes = _solid_png_bytes((210, 40, 40))
    space_bytes = _solid_png_bytes((40, 60, 210))
    notes_img = ws / f"notes.png"
    pct_img = ws / f"report%20.png"
    space_img = ws / f"report .png"
    notes_img.write_bytes(notes_bytes)
    pct_img.write_bytes(pct_bytes)
    space_img.write_bytes(space_bytes)

    empty_host_notes = _path_to_file_url(str(notes_img))
    assert empty_host_notes.startswith(f"file:///")
    localhost_notes = empty_host_notes.replace(
        f"file:///",
        f"file://localhost/",
        1,
    )
    localhost_pct = _path_to_file_url(str(pct_img)).replace(
        f"file:///",
        f"file://localhost/",
        1,
    )

    msg_empty = Msg(
        name=f"user",
        role=f"user",
        content=[
            DataBlock(
                source=URLSource(
                    url=empty_host_notes,
                    media_type=f"image/png",
                ),
            ),
        ],
    )
    msg_local = Msg(
        name=f"user",
        role=f"user",
        content=[
            DataBlock(
                source=URLSource(
                    url=localhost_notes,
                    media_type=f"image/png",
                ),
            ),
        ],
    )
    msg_local_pct = Msg(
        name=f"user",
        role=f"user",
        content=[
            DataBlock(
                source=URLSource(
                    url=localhost_pct,
                    media_type=f"image/png",
                ),
            ),
        ],
    )

    frozen_count = await freeze_local_images_async(
        [msg_empty, msg_local, msg_local_pct],
    )
    assert frozen_count == 3
    empty_frozen = base64.b64decode(msg_empty.content[0].source.data)
    local_frozen = base64.b64decode(msg_local.content[0].source.data)
    pct_frozen = base64.b64decode(msg_local_pct.content[0].source.data)
    assert empty_frozen == notes_bytes
    assert local_frozen == empty_frozen
    assert pct_frozen == pct_bytes
    assert pct_frozen != space_bytes


def test_qq_plugin_version_bumped_and_old_host_compatible(
    tmp_path,
    monkeypatch,
):
    """Modified QQ plugin bumped plugin.json and tolerates older 2.3.x host."""
    manifest = json.loads(
        (_QQ_PLUGIN_DIR / f"plugin.json").read_text(encoding=f"utf-8"),
    )
    assert manifest[f"version"] == f"0.1.4"

    # Simulate an older 2.3.1 host missing newly added media_paths exports.
    old_media_paths = types.ModuleType(f"qwenpaw.utils.media_paths")
    monkeypatch.setitem(
        sys.modules,
        f"qwenpaw.utils.media_paths",
        old_media_paths,
    )

    spec = importlib.util.spec_from_file_location(
        f"qwenpaw_channel_qq._compat_test_media",
        _QQ_PLUGIN_DIR / f"qwenpaw_channel_qq" / f"media.py",
    )
    assert spec is not None and spec.loader is not None
    qq_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(qq_mod)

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

    qq = qq_mod.QQMedia(MagicMock(), {f"workspace_dir": str(ws)})
    assert qq._safe_path(inside_verbatim).read_bytes() == b"ok"
    with pytest.raises(qq_mod.QQDeliveryError):
        qq._safe_path(out_file)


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
