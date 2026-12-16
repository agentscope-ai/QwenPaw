# -*- coding: utf-8 -*-
"""Tests for runtime vs strict source digest verification in channel workers."""

from __future__ import annotations

from dataclasses import replace
import json
import os

import pytest
import pytest_asyncio

from qwenpaw.app.channels.process_supervisor import (
    ChannelProcess,
    ChannelProcessError,
)
from tests.channel_support.host import Host, KEY
from tests.channel_support.process import alive


@pytest_asyncio.fixture
async def host(tmp_path, monkeypatch):
    """Create an isolated real channel host fixture."""
    case = await Host.create(tmp_path, monkeypatch)
    if os.name == "nt":
        case.registry.channel_runtime = replace(
            case.registry.channel_runtime,
            startup_timeout=20,
        )
    yield case
    await case.close()


@pytest.mark.asyncio
async def test_runtime_start_allows_extra_files_and_auto_restart(host):
    """Runtime channel start and restart skip full-directory SHA checks."""
    ws = await host.workspace("runtime-sha")
    await host.loader.load_plugin_from_path(host.artifact())
    channel, before = await host.identity(ws)
    assert alive(before["pid"])

    # Simulate runtime cache/temp file creation inside the plugin directory.
    (host.installed / "runtime_temp.log").write_text(
        "runtime noise\n",
        encoding="utf-8",
    )

    # Restarting the channel via runtime path must succeed without
    # SOURCE_REVISION_MISMATCH.
    result = await ws.channel_manager.restart_channel(KEY)
    assert result["status"] == "restarted"
    channel_after, after = await host.identity(ws)
    assert alive(after["pid"]) and after["pid"] != before["pid"]
    assert (
        channel_after.channel_process.observed_hello["source_revision"]
        == channel.channel_process.observed_hello["source_revision"]
    )

    # Strict audit / probe paths must still reject directory tampering.
    row = host.registry.get_channel_registration(KEY)
    assert row is not None
    spec = channel._launch_spec
    assert spec.verify_source_digest is True
    strict_process = ChannelProcess()
    with pytest.raises(
        ChannelProcessError,
        match="^SOURCE_REVISION_MISMATCH$",
    ):
        await strict_process.audit(spec)


@pytest.mark.asyncio
async def test_runtime_start_rejects_descriptor_and_requirements_tamper(host):
    """Runtime start still blocks channel.json and requirements mutations."""
    ws = await host.workspace("runtime-contract")
    await host.loader.load_plugin_from_path(host.artifact())
    await host.identity(ws)

    # Tamper channel.json descriptor -> DESCRIPTOR_CHANGED.
    descriptor_path = host.installed / "channel.json"
    original_descriptor = descriptor_path.read_text(encoding="utf-8")
    payload = json.loads(original_descriptor)
    payload["label"]["en"] = "Tampered Channel"
    descriptor_path.write_text(json.dumps(payload), encoding="utf-8")
    try:
        with pytest.raises(
            ChannelProcessError,
            match="^DESCRIPTOR_CHANGED$",
        ):
            await ws.channel_manager.restart_channel(KEY)
    finally:
        descriptor_path.write_text(original_descriptor, encoding="utf-8")

    # Re-start cleanly after restoring descriptor.
    await ws.channel_manager.start_one(KEY, ws._config)
    await host.identity(ws)

    # Tamper requirements.txt -> REQUIREMENTS_CHANGED.
    req_path = host.installed / "requirements.txt"
    original_req = req_path.read_text(encoding="utf-8")
    req_path.write_text("unexpected-dep==1.0.0\n", encoding="utf-8")
    try:
        with pytest.raises(
            ChannelProcessError,
            match="^REQUIREMENTS_CHANGED$",
        ):
            await ws.channel_manager.restart_channel(KEY)
    finally:
        req_path.write_text(original_req, encoding="utf-8")


@pytest.mark.asyncio
async def test_worker_runtime_mode_skips_sha_and_validates_contract(
    host,
    monkeypatch,
):
    """Worker itself skips directory SHA in runtime mode but guards contract."""
    ws = await host.workspace("worker-runtime")
    await host.loader.load_plugin_from_path(host.artifact())
    channel, _ = await host.identity(ws)
    runtime_spec = replace(channel._launch_spec, verify_source_digest=False)

    # Add an extra file after host _prepare_spec; worker still starts cleanly.
    process = ChannelProcess()
    original_prepare = process._prepare_spec

    def prepare_then_add_noise(spec):
        prepared = original_prepare(spec)
        (host.installed / "after_prepare.tmp").write_text(
            "noise\n",
            encoding="utf-8",
        )
        return prepared

    monkeypatch.setattr(process, "_prepare_spec", prepare_then_add_noise)
    try:
        await process.audit(runtime_spec)
        await process.start(runtime_spec)
        assert (
            process.observed_hello["source_revision"]
            == runtime_spec.source_revision
        )
    finally:
        await process.stop()

    # Tamper requirements.txt after host _prepare_spec -> worker rejects with
    # REQUIREMENTS_CHANGED.
    req_path = host.installed / "requirements.txt"
    original_req = req_path.read_text(encoding="utf-8")
    process2 = ChannelProcess()
    original_prepare2 = process2._prepare_spec

    def prepare_then_tamper_req(spec):
        prepared = original_prepare2(spec)
        req_path.write_text("tampered-after-prepare==9.9\n", encoding="utf-8")
        return prepared

    monkeypatch.setattr(process2, "_prepare_spec", prepare_then_tamper_req)
    try:
        with pytest.raises(
            ChannelProcessError,
            match="^REQUIREMENTS_CHANGED$",
        ):
            await process2.start(runtime_spec)
    finally:
        await process2.stop()
        req_path.write_text(original_req, encoding="utf-8")
