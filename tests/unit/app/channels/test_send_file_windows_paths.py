# -*- coding: utf-8 -*-
"""Windows path fidelity from file staging through QQ and model history."""

from __future__ import annotations

import base64
import errno
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import quote, unquote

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
from qwenpaw.agents.utils import image_freezing as image_freezing_mod
from qwenpaw.agents.utils import message_processing as mp
from qwenpaw.agents.utils.image_freezing import freeze_local_images_async
from qwenpaw.app.channels import utils as channel_utils_mod
from qwenpaw.app.channels.isolated_proxy import (
    ChannelDeliveryError,
    IsolatedChannelProxy,
)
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
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.config.context import (
    current_project_dir,
    current_project_dirs,
    current_workspace_dir,
)
from qwenpaw.utils import outbound_media as outbound_media_mod
from qwenpaw.utils.media_paths import (
    to_windows_extended_path,
    windows_path_utf16_len,
)
from qwenpaw.utils.outbound_media import (
    cleanup_outbound_media,
    update_outbound_media,
)

from tests.channel_support.driver import module

qq_media = module(f"qq", f"media")
QQMedia = qq_media.QQMedia
QQDeliveryError = qq_media.QQDeliveryError
_QQ_PLUGIN_DIR = Path(qq_media.__file__).parents[1]

windows = pytest.mark.skipif(os.name != f"nt", reason=f"Windows filesystem")
ROUTE = {f"message_type": f"c2c", f"sender_id": f"U1", f"message_id": f"M1"}


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / f"ws"
    root.mkdir()
    if os.name == f"nt":
        root = Path(to_windows_extended_path(str(root)))
    tokens = [
        current_workspace_dir.set(root),
        current_project_dir.set(None),
        current_project_dirs.set(None),
    ]
    try:
        yield root
    finally:
        for token in reversed(tokens):
            token.var.reset(token)


@pytest.fixture
def formatter():
    return mf._create_file_block_support_formatter(OpenAIChatFormatter)()


def _make_proxy(
    workspace_dir: Path,
    *,
    extra_config: dict | None = None,
    channel_process=None,
) -> IsolatedChannelProxy:
    descriptor_path = _QQ_PLUGIN_DIR / f"channel.json"
    descriptor = SharedChannelDescriptor.load(descriptor_path)
    launch_spec = LaunchSpec(
        python_executable=sys.executable,
        support_root=_QQ_PLUGIN_DIR,
        code_root=_QQ_PLUGIN_DIR,
        descriptor_path=descriptor_path,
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
        channel_process=channel_process or MagicMock(),
        workspace_dir=workspace_dir,
    )


async def _prepare(path):
    chunk = await send_file_to_user(str(path))
    assert chunk.state == ToolResultState.SUCCESS
    assert chunk.content[1].text == f"File prepared for delivery."
    assert f"/?/" not in str(chunk.content[0].source.url)
    return chunk.content[0]


def _part(block):
    items = blocks_to_semantic_parts([block], ChannelDisplayConfig())
    return items[0].part.model_dump(mode=f"json", exclude_none=True)


def _local(block):
    return Path(file_url_to_local_path(str(block.source.url)))


async def _upload(config, part, name, payload, check_pin=None):
    async def request(method, path, body, **kwargs):
        if path.endswith(f"/files"):
            if check_pin:
                check_pin()
            uploads.append(body)
            return {f"file_info": f"receipt"}
        return {f"id": f"msg"}

    uploads = []
    platform = MagicMock()
    platform._file_io = AsyncMock(side_effect=lambda fn, *args: fn(*args))
    platform._next_seq.return_value = 1
    platform._api_request_async = request
    await QQMedia(platform, config).send(ROUTE, part, reply=True)
    assert len(uploads) == 1
    assert uploads[0][f"file_name"] == name
    assert base64.b64decode(uploads[0][f"file_data"]) == payload


@pytest.mark.parametrize(f"inside", [True, False])
@pytest.mark.parametrize(
    f"name",
    [f"报告.txt", f"report#1.txt", f"report%20.txt", f"report .txt"],
)
async def test_qq_upload_from_legacy_workspace(
    tmp_path,
    workspace,
    inside,
    name,
):
    """Accept equivalent workspace spellings and preserve custom media_dir."""
    custom = workspace / f"custom"
    proxy = _make_proxy(workspace, extra_config={f"media_dir": str(custom)})
    config = proxy._launch_spec.config
    assert Path(config[f"media_dir"]) == custom
    path = (tmp_path / f"ws" if inside else tmp_path) / name
    payload = name.encode()
    path.write_bytes(payload)
    block = await _prepare(path)
    url = str(block.source.url)
    assert (f"/media/outbound/" in url) == (not inside)
    assert _local(block).is_file()
    await _upload(config, _part(block), name, payload)
    if not inside:
        with pytest.raises(QQDeliveryError) as exc:
            QQMedia(MagicMock(), config)._safe_path(path)
        assert exc.value.reason_code == f"MEDIA_PATH_UNAUTHORIZED"


async def _deliver(workspace, block, payload, outcome=f"acknowledged"):
    """Inspect the pin at the actual IPC or QQ upload boundary."""
    process = MagicMock()
    proxy = _make_proxy(workspace, channel_process=process)
    staged = (
        Path(to_windows_extended_path(str(_local(block))))
        if os.name == f"nt"
        else _local(block)
    )
    state = staged.parent.parent / f".state.json"
    observed = []

    def pending():
        return json.loads(state.read_text(encoding=f"utf-8"))[f"pending"]

    async def call(method, params):
        assert method == f"channel.send"
        delivery_id = params[f"delivery_id"]
        observed.append(delivery_id)

        def check_pin():
            assert pending() == [delivery_id]

        check_pin()
        if outcome == f"timeout":
            raise ChannelCallUnknown(f"timeout", method, 1)
        if outcome == f"acknowledged":
            await _upload(
                proxy._launch_spec.config,
                params[f"content_parts"][0],
                block.name,
                payload,
                check_pin,
            )
            return {f"delivery_id": delivery_id, f"state": outcome}
        return {
            f"delivery_id": delivery_id,
            f"state": outcome,
            f"reason_code": f"MEDIA_TYPE_UNSUPPORTED"
            if outcome == f"failed"
            else f"PLATFORM_RESULT_UNKNOWN",
        }

    process.call = call
    handle = f"qq:reply:1"
    operation = proxy._send_operation_immediate(
        handle,
        {f"response_handle": handle},
        f"message.create",
        content_parts=[_part(block)],
    )
    if outcome == f"acknowledged":
        await operation
    else:
        error = (
            ChannelCallUnknown
            if outcome == f"timeout"
            else ChannelDeliveryError
        )
        with pytest.raises(error):
            await operation
    assert len(observed) == 1
    retained = outcome in (f"timeout", f"unknown")
    assert pending() == (observed if retained else [])
    return staged, state


@pytest.mark.parametrize(
    f"outcome",
    [f"acknowledged", f"failed", f"timeout", f"unknown"],
)
async def test_pending_outcomes(tmp_path, workspace, outcome):
    source = tmp_path / f"outside.txt"
    source.write_bytes(b"staged")
    await _deliver(workspace, await _prepare(source), b"staged", outcome)


@windows
async def test_short_staged_path(tmp_path, workspace):
    source = tmp_path / f"outside.txt"
    source.write_bytes(b"staged")
    staged = await outbound_media_mod.stage_outbound_file(source)
    assert staged.is_relative_to(tmp_path / f"ws" / f"media" / f"outbound")
    assert staged.read_bytes() == b"staged"


@windows
@pytest.mark.parametrize(f"suffix", [f".", f" "])
async def test_verbatim_sibling(tmp_path, workspace, suffix):
    ordinary = workspace / f"notes"
    ordinary.write_bytes(b"ordinary")
    exact = workspace / f"notes{suffix}"
    exact.write_bytes(b"exact")
    staged_copy: Path | None = None
    try:
        raw = str(tmp_path / f"ws" / exact.name)
        assert Path(file_url_to_local_path(raw)).read_bytes() == b"exact"
        url = mp._local_file_url(raw)
        assert Path(file_url_to_local_path(url)).read_bytes() == b"exact"
        assert (
            Path(file_url_to_local_path(str(exact))).read_bytes() == b"exact"
        )
        assert ordinary.read_bytes() == b"ordinary"
        block = await _prepare(exact)
        assert block.name == exact.name
        staged_copy = _local(block)
        assert staged_copy.read_bytes() == b"exact"
        await _deliver(workspace, block, b"exact")
        result = mf._read_local_media(
            mf._file_url_to_path(str(block.source.url)),
        )
        assert base64.b64decode(result.encoded) == b"exact"
    finally:
        if staged_copy is not None:
            staged_copy.unlink(missing_ok=True)
        exact.unlink(missing_ok=True)
    qq = QQMedia(MagicMock(), {f"workspace_dir": str(workspace)})
    with pytest.raises(QQDeliveryError) as exc:
        await qq.send(
            ROUTE,
            {f"type": f"file", f"file_url": _path_to_file_url(str(exact))},
        )
    assert exc.value.reason_code == f"MEDIA_FILE_NOT_FOUND"


@windows
async def test_distinct_unicode_names(workspace):
    nfc = workspace / f"caf\u00e9.txt"
    nfd = workspace / f"cafe\u0301.txt"
    nfc.write_bytes(b"nfc")
    nfd.write_bytes(b"nfd")
    assert nfc.stat().st_ino != nfd.stat().st_ino
    for path in (nfd, nfc, Path(nfd.name)):
        block = await _prepare(path)
        await _upload(
            {f"workspace_dir": str(workspace)},
            _part(block),
            path.name,
            (workspace / path).read_bytes(),
        )
    nfd.unlink()
    missing = await send_file_to_user(str(nfd))
    assert missing.state == ToolResultState.ERROR


async def test_immediate_errors(workspace, monkeypatch):
    (workspace / f"report .txt").write_bytes(b"space")
    for name in (f"missing.txt", f"report%20.txt", f".", f"bad\x00name"):
        result = await send_file_to_user(str(workspace / name))
        assert result.state == ToolResultState.ERROR
    failure = AsyncMock(side_effect=RuntimeError(f"quota exceeded"))
    monkeypatch.setattr(send_file, f"stage_outbound_file", failure)
    result = await send_file_to_user(str(workspace / f"report .txt"))
    assert result.state == ToolResultState.ERROR
    assert f"quota exceeded" in result.content[0].text


def _solid_png_bytes(rgb: tuple[int, int, int]) -> bytes:
    """Create a small deterministic PNG in memory."""
    buf = BytesIO()
    Image.new(f"RGB", (12, 12), rgb).save(buf, format=f"PNG")
    return buf.getvalue()


def _history(*blocks):
    name = f"send_file_to_user"
    return [
        Msg(name=f"user", role=f"user", content=[TextBlock(text=f"hi")]),
        Msg(
            name=f"assistant",
            role=f"assistant",
            content=[
                ToolCallBlock(id=f"call", name=name, input=f"{{}}"),
                ToolResultBlock(id=f"call", name=name, output=list(blocks)),
            ],
        ),
    ]


def _block(url, mime=f"image/png"):
    return DataBlock(source=URLSource(url=url, media_type=mime))


def _images(wire):
    return [
        base64.b64decode(item[f"image_url"][f"url"].split(f",", 1)[1])
        for msg in wire
        if isinstance(msg.get(f"content"), list)
        for item in msg[f"content"]
        if item.get(f"type") == f"image_url"
    ]


async def test_literal_percent_and_space(workspace, formatter):
    files = [workspace / f"report%20.png", workspace / f"report .png"]
    images = [_solid_png_bytes(rgb) for rgb in ((210, 40, 40), (40, 60, 210))]
    for file, image in zip(files, images):
        file.write_bytes(image)
    blocks = []
    for file, image in zip(files, images):
        block = await _prepare(file)
        blocks.append(block)
        await _upload(
            {f"workspace_dir": str(workspace)},
            _part(block),
            file.name,
            image,
        )
        source = {f"type": f"url", f"url": str(file)}
        msg = msg_from_dict(
            {
                f"id": f"m",
                f"name": f"user",
                f"role": f"user",
                f"content": [{f"type": f"image", f"source": source}],
            },
        )
        for url in (
            _ensure_url_scheme(str(file)),
            mp._local_file_url(str(file)),
            str(msg.content[0].source.url),
        ):
            assert Path(file_url_to_local_path(url)).read_bytes() == image
    assert f"%2520" in str(blocks[0].source.url)
    assert _images(await formatter.format(_history(*blocks))) == images
    for host in (f"file:///", f"file://localhost/"):
        refs = [
            _block(str(b.source.url).replace(f"file:///", host, 1))
            for b in blocks
        ]
        msgs = _history(*refs)
        assert await freeze_local_images_async(msgs) == 2
        assert _images(await formatter.format(msgs)) == images


def test_compat_long_encoded_chinese_path_survives_enametoolong(
    tmp_path,
    monkeypatch,
):
    """Long percent-encoded Chinese paths fall back cleanly on ENAMETOOLONG."""
    name = f"\u89c4\u5212" * 20 + f".png"
    target = tmp_path / name
    payload = _solid_png_bytes((90, 140, 200))
    target.write_bytes(payload)

    encoded_name = quote(name)
    assert len(encoded_name) > 255
    encoded_path = str(tmp_path / encoded_name)

    orig_exists = Path.exists

    def _raise_enametoolong(self, *args, **kwargs):
        if len(self.name.encode(f"utf-8")) > 255:
            raise OSError(errno.ENAMETOOLONG, f"File name too long", str(self))
        return orig_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, f"exists", _raise_enametoolong)

    url = _ensure_url_scheme(encoded_path)
    assert Path(file_url_to_local_path(url)).read_bytes() == payload

    msg = msg_from_dict(
        {
            f"id": f"m-cn-long",
            f"name": f"user",
            f"role": f"user",
            f"content": [
                {
                    f"type": f"image",
                    f"source": {f"type": f"url", f"url": encoded_path},
                },
            ],
        },
    )
    msg_url = str(msg.content[0].source.url)
    assert Path(file_url_to_local_path(msg_url)).read_bytes() == payload


async def test_image_freezing_preserves_trailing_space_raw_path(
    tmp_path,
    workspace,
    monkeypatch,
):
    """Raw image paths with trailing spaces must not load the sibling image."""
    red = _solid_png_bytes((220, 30, 30))
    blue = _solid_png_bytes((30, 60, 220))
    ordinary = workspace / f"photo.png"
    spaced = workspace / f"photo.png "
    ordinary.write_bytes(red)
    spaced.write_bytes(blue)
    try:
        raw_spaced = str((tmp_path / f"ws") / f"photo.png ")
        msg = {
            f"content": [
                {
                    f"type": f"image",
                    f"source": {
                        f"type": f"url",
                        f"url": raw_spaced,
                        f"media_type": f"image/png",
                    },
                },
            ],
        }
        assert await freeze_local_images_async([msg]) == 1
        frozen = msg[f"content"][0][f"source"][f"data"]
        assert base64.b64decode(frozen) == blue
    finally:
        spaced.unlink(missing_ok=True)

    # Verify POSIX raw paths preserve all literal whitespace (space/tab/LF/CR).
    monkeypatch.setattr(
        channel_utils_mod,
        f"os",
        SimpleNamespace(name=f"posix"),
    )
    monkeypatch.setattr(channel_utils_mod, f"url2pathname", unquote)
    for posix_raw in (
        f"/tmp/photo.png ",
        f"/tmp/photo.png\t",
        f"/tmp/photo.png\n",
        f"/tmp/photo.png\r",
        f" photo.png",
    ):
        assert file_url_to_local_path(posix_raw) == posix_raw
        resolved = image_freezing_mod._local_path_from_url(posix_raw)
        assert resolved is not None
        assert resolved.as_posix() == posix_raw
    assert file_url_to_local_path(f"  \t\n  ") is None
    assert file_url_to_local_path(f"  file:///tmp/photo.png  ") == (
        f"/tmp/photo.png"
    )


@pytest.mark.parametrize(
    f"raw_expiry",
    [f"1" + f"0" * 400, f"true"],
    ids=[f"huge-int", f"bool"],
)
async def test_history_overflow_expiry_does_not_abort_image_freezing(
    tmp_path,
    workspace,
    formatter,
    raw_expiry,
):
    """Huge or bool expires_at degrades cleanly without OverflowError."""
    bad_src = tmp_path / f"bad.png"
    good_src = tmp_path / f"good.png"
    good_bytes = _solid_png_bytes((40, 200, 80))
    bad_src.write_bytes(_solid_png_bytes((200, 40, 40)))
    good_src.write_bytes(good_bytes)

    bad_payload = _local(await _prepare(bad_src))
    good_block = await _prepare(good_src)
    bad_dir = bad_payload.parent
    state_file = bad_dir.parent / f".state.json"
    state_file.write_text(
        f'{{"schema":"qwenpaw.outbound-media.v1","name":"bad.png",'
        f'"pending":[],"expires_at":{raw_expiry}}}',
        encoding=f"utf-8",
    )

    bad_dir_block = _block(_path_to_file_url(str(bad_dir)))
    msgs = _history(bad_dir_block, good_block)

    assert await freeze_local_images_async(msgs) == 2
    out_blocks = msgs[1].content[1].output
    assert isinstance(out_blocks[0], TextBlock)
    assert f"Image unavailable" in out_blocks[0].text
    assert isinstance(out_blocks[1], DataBlock)
    assert base64.b64decode(out_blocks[1].source.data) == good_bytes

    wire = await formatter.format(msgs)
    assert _images(wire) == [good_bytes]

    # Cleanup must also treat overflow expiry as corrupt state, not crash.
    await cleanup_outbound_media(workspace)


async def test_history_overlong_state_filename_survives_enametoolong(
    tmp_path,
    workspace,
    formatter,
    monkeypatch,
):
    """Overlong .state.json filename degrades cleanly on ENAMETOOLONG."""
    bad_src = tmp_path / f"bad.png"
    good_src = tmp_path / f"good.png"
    good_bytes = _solid_png_bytes((40, 200, 80))
    bad_src.write_bytes(_solid_png_bytes((200, 40, 40)))
    good_src.write_bytes(good_bytes)

    bad_payload = _local(await _prepare(bad_src))
    good_block = await _prepare(good_src)
    bad_dir = bad_payload.parent
    state_file = bad_dir.parent / f".state.json"
    overlong_name = f"x" * 300 + f".png"
    state_file.write_text(
        json.dumps(
            {
                f"schema": f"qwenpaw.outbound-media.v1",
                f"name": overlong_name,
                f"pending": [],
                f"expires_at": 9999999999,
            },
        ),
        encoding=f"utf-8",
    )

    orig_is_symlink = Path.is_symlink
    orig_is_file = Path.is_file

    def _guard_symlink(self):
        if len(self.name.encode(f"utf-8")) > 255:
            raise OSError(errno.ENAMETOOLONG, f"File name too long", str(self))
        return orig_is_symlink(self)

    def _guard_is_file(self):
        if len(self.name.encode(f"utf-8")) > 255:
            raise OSError(errno.ENAMETOOLONG, f"File name too long", str(self))
        return orig_is_file(self)

    monkeypatch.setattr(Path, f"is_symlink", _guard_symlink)
    monkeypatch.setattr(Path, f"is_file", _guard_is_file)

    bad_dir_block = _block(_path_to_file_url(str(bad_dir)))
    msgs = _history(bad_dir_block, good_block)

    assert await freeze_local_images_async(msgs) == 2
    out_blocks = msgs[1].content[1].output
    assert isinstance(out_blocks[0], TextBlock)
    assert f"Image unavailable" in out_blocks[0].text
    assert isinstance(out_blocks[1], DataBlock)
    assert base64.b64decode(out_blocks[1].source.data) == good_bytes

    wire = await formatter.format(msgs)
    assert _images(wire) == [good_bytes]
    await cleanup_outbound_media(workspace)


@pytest.mark.parametrize(f"freeze", [False, True])
@pytest.mark.parametrize(
    f"case",
    [f"file", f"entry", f"data", f"corrupt", f"deleted", f"unrelated"],
)
async def test_history_resolution(
    tmp_path,
    workspace,
    formatter,
    freeze,
    case,
    caplog,
):
    """Test both direct formatting and the agent's freeze-first order."""
    source = tmp_path / f"截图-规划.png"
    image = _solid_png_bytes((30, 180, 90))
    source.write_bytes(image)
    payload = _local(await _prepare(source))
    data = payload.parent
    state = data.parent / f".state.json"
    target = {f"file": payload, f"entry": data.parent}.get(case, data)
    if case == f"corrupt":
        state.write_text(f"{{invalid", encoding=f"utf-8")
    elif case == f"deleted":
        payload.unlink()
    elif case == f"unrelated":
        target = workspace / f"other" / data.parent.name / f"data"
        target.mkdir(parents=True)
        (target.parent / state.name).write_bytes(state.read_bytes())
        (target / source.name).write_bytes(image)
    url = _path_to_file_url(str(target))
    if os.name == f"nt" and case in (f"file", f"data"):
        url = url.replace(f"file:///", f"file://?/", 1)
        assert _is_local_file_url(url)
        assert _abspath_from_url(url) == target.as_posix()
    msgs = _history(_block(url))
    expected = case in (f"file", f"entry", f"data")
    if freeze:
        assert await freeze_local_images_async(msgs) == 1
        frozen = msgs[1].content[1].output[0]
        if expected:
            assert base64.b64decode(frozen.source.data) == image
        else:
            assert f"Image unavailable" in frozen.text
    wire = await formatter.format(msgs)
    if expected:
        assert _images(wire) == [image]
        assert f"Media file no longer exists" not in caplog.text
        if case == f"file" and not freeze:
            payload.unlink()
            wire = await formatter.format(_history(_block(url)))
            assert f"file deleted from disk" in str(wire)
    else:
        assert not _images(wire)
        assert f"Image unavailable" in str(wire)


async def test_text_history_reads_state_once_off_loop(
    tmp_path,
    workspace,
    formatter,
    monkeypatch,
):
    source = tmp_path / f"report.txt"
    source.write_bytes(b"report")
    directory = _local(await _prepare(source)).parent
    messages = _history(
        _block(_path_to_file_url(str(directory)), f"text/plain"),
    )
    reads = []
    original = outbound_media_mod._read_state

    def read_state(entry):
        reads.append(threading.get_ident())
        return original(entry)

    monkeypatch.setattr(outbound_media_mod, f"_read_state", read_state)
    wire = await formatter.format(messages)
    assert len(reads) == 1
    assert threading.get_ident() not in reads
    assert f"/data/report.txt" in str(wire)


async def test_only_staged_files_schedule_pin_io(workspace, monkeypatch):
    offload = AsyncMock()
    monkeypatch.setattr(outbound_media_mod, f"run_sync_io", offload)
    parts = [
        {f"type": f"text", f"text": f"hello"},
        {
            f"type": f"file",
            f"file_url": _path_to_file_url(str(workspace / f"a")),
        },
    ]
    for pending in (True, False):
        await update_outbound_media(
            workspace,
            parts,
            f"plain",
            pending=pending,
        )
    offload.assert_not_awaited()
    entry = workspace / f"media" / f"outbound" / (f"a" * 32)
    url = _path_to_file_url(str(entry / f"data" / f"a.txt"))
    part = {f"type": f"file", f"file_url": url}
    nested = [{f"type": f"tool_result", f"output": [part]}]
    await update_outbound_media(workspace, nested, f"staged", pending=True)
    offload.assert_awaited_once_with(
        outbound_media_mod._update,
        workspace,
        [part],
        f"staged",
        True,
    )


@pytest.mark.parametrize(f"host", [f"", f"localhost", f"LOCALHOST"])
@pytest.mark.parametrize(
    f"encoded,actual",
    [(f"%20", f" "), (f"%2520", f"%20"), (f"%23", f"#")],
)
def test_channel_url_decoding(host, encoded, actual):
    root = f"C:/demo" if os.name == f"nt" else f"tmp"
    url = f"file://{host}/{root}/report{encoded}.txt"
    folder = Path(root) if os.name == f"nt" else Path(f"/tmp")
    assert file_url_to_local_path(url) == str(folder / f"report{actual}.txt")
    assert file_url_to_local_path(f"file://localhost") is None
    assert file_url_to_local_path(f"https://example.com/?/C:/file") is None


def test_file_url_unc_host_preserved_cross_platform(monkeypatch):
    """Non-localhost file:// URI keeps UNC host across POSIX and Windows."""
    url = f"file://server/share/pic.png"
    assert mf._file_url_to_path(url) == f"//server/share/pic.png"

    monkeypatch.setattr(
        channel_utils_mod,
        f"os",
        SimpleNamespace(name=f"posix"),
    )
    monkeypatch.setattr(channel_utils_mod, f"url2pathname", unquote)
    assert file_url_to_local_path(url) == f"//server/share/pic.png"
    frozen_path = image_freezing_mod._local_path_from_url(url)
    assert frozen_path is not None
    assert frozen_path.as_posix() == f"//server/share/pic.png"


@windows
def test_explicit_windows_paths():
    short = f"C:\\demo\\report.txt"
    long = str(Path(f"C:/").joinpath(*([f"a" * 36] * 9), f"report.txt"))
    extended = to_windows_extended_path(long)
    assert file_url_to_local_path(to_windows_extended_path(short)) == short
    assert file_url_to_local_path(f"  file:///C:/demo/report.txt  ") == short
    assert file_url_to_local_path(f"file:///?/C:/demo/report.txt") == short
    assert (
        file_url_to_local_path(f"file://server/share/pic.png")
        == f"\\\\server\\share\\pic.png"
    )
    assert (
        file_url_to_local_path(f"C:\\demo\\notes ")
        == f"\\\\?\\C:\\demo\\notes "
    )
    assert file_url_to_local_path(extended) == extended
    assert file_url_to_local_path(_path_to_file_url(extended)) == long
    with pytest.raises(ValueError, match=f"device path"):
        _path_to_file_url(f"\\\\?\\Volume{{1234}}\\notes.txt")


@pytest.fixture
def long_directory(tmp_path):
    directory = Path(to_windows_extended_path(str(tmp_path))) / f"deep"
    tree = directory
    for i in range(6):
        directory /= f"segment_{i}_" + f"x" * 38
    directory.mkdir(parents=True)
    try:
        yield directory
    finally:
        shutil.rmtree(tree)


@windows
async def test_long_workspace_and_sqlite(long_directory, tmp_path):
    verbatim_ws = long_directory
    token = current_workspace_dir.set(verbatim_ws)
    try:
        config = _make_proxy(verbatim_ws)._launch_spec.config
        source = verbatim_ws / f"report_长路径.txt"
        source.write_bytes(b"inside")
        block = await _prepare(source)
        await _upload(config, _part(block), source.name, b"inside")
        outside = tmp_path / f"outside"
        outside.write_bytes(b"outside")
        with pytest.raises(QQDeliveryError) as exc:
            QQMedia(MagicMock(), config)._safe_path(outside)
        assert exc.value.reason_code == f"MEDIA_PATH_UNAUTHORIZED"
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
        current_workspace_dir.reset(token)


@pytest.fixture
def legacy_windows(monkeypatch):
    """Simulate Win32 MAX_PATH across file checks, open, rename and cleanup."""

    def too_long(path):
        if not isinstance(path, (str, Path)):
            return False
        return (
            not str(path).startswith(f"\\\\?\\")
            and windows_path_utf16_len(str(path)) >= 260
        )

    def restrict(owner, name, *, check=False):
        original = getattr(owner, name)

        def limited(path, *args, **kwargs):
            if too_long(path) or (name == f"replace" and too_long(args[0])):
                if check:
                    return False
                raise FileNotFoundError(str(path))
            return original(path, *args, **kwargs)

        monkeypatch.setattr(owner, name, limited)

    for name in (f"isfile", f"exists"):
        restrict(os.path, name, check=True)
    for name in (f"is_file", f"exists"):
        restrict(Path, name, check=True)
    for name in (f"lstat", f"open", f"unlink", f"replace"):
        restrict(Path, name)
    restrict(os, f"open")


@windows
@pytest.mark.parametrize(f"deep_root", [False, True])
async def test_legacy_windows_deep_file(
    tmp_path,
    long_directory,
    legacy_windows,
    deep_root,
):
    source = long_directory / f"deep.txt"
    source.write_bytes(b"deep")
    root = long_directory if deep_root else tmp_path
    config = {f"workspace_dir": str(root)}
    part = {f"type": f"file", f"file_url": _path_to_file_url(str(source))}
    await _upload(config, part, source.name, b"deep")


@windows
async def test_long_staged_name(tmp_path, workspace, legacy_windows):
    name = f"rep_" + f"\U00020000" * 98 + f".txt"
    source = Path(to_windows_extended_path(str(tmp_path / name)))
    source.write_bytes(b"long")
    try:
        block = await _prepare(source)
        assert block.name == name
        staged, state = await _deliver(workspace, block, b"long")
        assert windows_path_utf16_len(str(staged)) >= 265
        meta = json.loads(state.read_text(encoding=f"utf-8"))
        meta[f"expires_at"] = 0
        state.write_text(json.dumps(meta), encoding=f"utf-8")
        await cleanup_outbound_media(workspace)
        assert not staged.exists()
        assert not state.exists()
        assert not state.parent.exists()
    finally:
        source.unlink(missing_ok=True)


@pytest.fixture
def legacy_qq():
    """Load the plugin without the new host's media path helpers."""
    spec = importlib.util.spec_from_file_location(
        f"qwenpaw_channel_qq._compat_test_media",
        _QQ_PLUGIN_DIR / f"qwenpaw_channel_qq" / f"media.py",
    )
    assert spec is not None and spec.loader is not None
    qq_mod = importlib.util.module_from_spec(spec)
    module_name = f"qwenpaw.utils.media_paths"
    with patch.dict(sys.modules, {module_name: types.ModuleType(module_name)}):
        spec.loader.exec_module(qq_mod)
    return qq_mod


def test_qq_old_host_compatible(tmp_path, legacy_qq):
    ws = tmp_path / f"ws"
    ws.mkdir()
    inside = ws / f"ok.txt"
    inside.write_bytes(b"ok")
    if os.name == f"nt":
        inside = Path(to_windows_extended_path(str(inside)))
    qq = legacy_qq.QQMedia(MagicMock(), {f"workspace_dir": str(ws)})
    assert qq._safe_path(inside).read_bytes() == b"ok"
    with pytest.raises(legacy_qq.QQDeliveryError):
        qq._safe_path(tmp_path)


@windows
@pytest.mark.parametrize(f"host", [f"legacy", f"current", f"prefixed"])
@pytest.mark.parametrize(
    f"name",
    [f"a.png", f"notes.", f"x" * 220],
    ids=[f"short", f"literal", f"long"],
)
async def test_qq_download_path(tmp_path, workspace, legacy_qq, host, name):
    platform = MagicMock()
    platform._request = AsyncMock(
        return_value=MagicMock(status_code=200, content=b"download"),
    )
    platform._file_io = AsyncMock(side_effect=lambda fn, data: fn(data))
    plugin = legacy_qq if host == f"legacy" else qq_media
    root = tmp_path / f"ws"
    configured = workspace if host == f"prefixed" else root
    qq = plugin.QQMedia(platform, {f"workspace_dir": str(configured)})
    directory = root / f"media"
    directory.mkdir()
    sibling = directory / f"notes"
    sibling.write_bytes(b"original")
    expected = (root if name == f"a.png" else workspace) / f"media" / name
    try:
        path = await qq._download(f"https://example.org/file", name)
        assert sibling.read_bytes() == b"original"
        assert path == str(expected)
        assert expected.read_bytes() == b"download"
    finally:
        expected.unlink(missing_ok=True)
