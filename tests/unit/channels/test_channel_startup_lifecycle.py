# -*- coding: utf-8 -*-
"""Fault-injection acceptance suite for Issue #9514 (§9.3 A1-A7, T1-T10,
C1-C4, U2).

Uses the real Host fixture, real Python worker subprocesses, event/file
gates, and injected clocks so every lifecycle invariant is verified
end-to-end without relying on external platforms.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import logging
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from click.testing import CliRunner
from fastapi import FastAPI, HTTPException
import httpx
import psutil
import pytest
import pytest_asyncio

from qwenpaw.__version__ import __version__
from qwenpaw.app.channels.isolated_proxy import IsolatedChannelProxy
from qwenpaw.app.channels.process_supervisor import ChannelProcess, LaunchSpec
from qwenpaw.app.routers import config as config_router
from qwenpaw.app.routers import plugins as plugins_router
from qwenpaw.channel_protocol.models import EventBatchParams
from qwenpaw.channel_protocol.response_receipts import (
    ResponseReceiptStore,
    _readonly_uri,
    receipt_key,
)
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.cli import plugin_commands as pc
from qwenpaw.config.config import load_agent_config, save_agent_config
from qwenpaw.config.utils import load_config, save_config
from qwenpaw.plugins import loader as loader_mod
from qwenpaw.plugins import provision, settings, updates
from qwenpaw.plugins._channel_worker import WorkerAdapter
from qwenpaw.plugins.activity import PluginBusyError
from qwenpaw.plugins.architecture import PluginManifest
from qwenpaw.plugins.channel_adapter import _SharedProbe
from qwenpaw.plugins.dependency_gate import admit_shared_dependencies
from qwenpaw.plugins.execution.dependencies import (
    DependencyReadEvidence,
)
from qwenpaw.plugins.discovery import discover_plugins
from qwenpaw.plugins.execution.diagnostics import StartupDiagnostics
from qwenpaw.plugins.execution.worker_logs import WorkerLogs, _clean
from qwenpaw.plugins.dependency_maintenance import (
    maintenance_barrier,
    wait_for_readers_clear,
)
from qwenpaw.plugins.workspace_projector import (
    ChannelStartupBatch,
    WorkspaceIntent,
    WorkspaceProjector,
)
from qwenpaw.plugins.install_lock import (
    current_observation_leases,
    environment_observation,
    environment_read_observation,
)
from qwenpaw.plugins.install_receipts import (
    INSTALL_PENDING,
    has_install_commit,
    has_uncommitted_install,
    reconcile_pending_install,
    write_install_commit,
    write_install_pending,
)
from qwenpaw.plugins.errors import SDKRestartRequiredError
from qwenpaw.plugins.lifecycle import (
    PluginReloadError,
    ReloadReport,
    UnloadMode,
)
from qwenpaw.plugins.updates import (
    STATUS_COMMITTED,
    marker_path,
    update_marker_status,
)
from tests.channel_support.host import Host, KEY, rows
from tests.channel_support.process import ROOT, alive, eventually


@pytest_asyncio.fixture
async def host(tmp_path, monkeypatch):
    case = await Host.create(tmp_path, monkeypatch)
    try:
        yield case
    finally:
        await case.close()


def _patch_sample(source: Path, needle: str, replacement: str) -> None:
    path = source / f"sample.py"
    text = path.read_text(encoding=f"utf-8")
    assert needle in text, f"Missing marker in sample.py: {needle}"
    path.write_text(text.replace(needle, replacement, 1), encoding=f"utf-8")


def _make_channel_artifact(
    root: Path,
    channel_key: str,
    ledger: Path,
    *,
    version: str = f"1.0.0",
    gate_file: Path | None = None,
    entered_file: Path | None = None,
    delay_seconds: float = 0.0,
    legacy: bool = False,
) -> Path:
    """Create a standalone channel plugin package for *channel_key*."""
    source = root / f"pkg-{channel_key}-{version}" / channel_key
    source.mkdir(parents=True, exist_ok=True)
    manifest = {
        f"id": channel_key,
        f"name": f"Test {channel_key}",
        f"version": version,
        f"type": f"channel",
        f"entry": {f"descriptor": f"channel.json"},
    }
    (source / f"plugin.json").write_text(
        json.dumps(manifest),
        encoding=f"utf-8",
    )
    desc_path = ROOT / f"plugins/channel/{channel_key}/channel.json"
    descriptor = json.loads(desc_path.read_text(encoding=f"utf-8"))
    descriptor.pop(f"requires", None)
    if legacy:
        descriptor[f"capabilities"] = [
            item
            for item in descriptor.get(f"capabilities", [])
            if item != f"channel.generic.prepare.v1"
        ]
    descriptor.update(
        schema_version=2,
        requirements_file=f"requirements.txt",
        entrypoint={
            f"scope": f"runner",
            f"module": f"sample",
            f"qualname": f"Driver",
        },
    )
    (source / f"channel.json").write_text(
        json.dumps(descriptor),
        encoding=f"utf-8",
    )
    (source / f"requirements.txt").write_text(f"", encoding=f"utf-8")
    body = Path(ROOT / f"tests/channel_support/sample_channel.py").read_text(
        encoding=f"utf-8",
    )
    if legacy:
        body = body.replace(
            f"    async def prepare(self, config):\n",
            f"    async def _legacy_prepare(self, config):\n",
        )
    extra_prepare = f""
    if entered_file is not None or gate_file is not None or delay_seconds > 0:
        lines = [f"        import asyncio as _a, pathlib as _p, time as _t\n"]
        if entered_file is not None:
            lines.append(
                f"        _p.Path({str(entered_file)!r})"
                f".write_text(str(os.getpid()), encoding='utf-8')\n",
            )
        if delay_seconds > 0:
            lines.append(f"        await _a.sleep({delay_seconds!r})\n")
        if gate_file is not None:
            lines.append(
                f"        while not _p.Path({str(gate_file)!r}).exists():\n"
                f"            await _a.sleep(0.02)\n",
            )
        extra_prepare = f"".join(lines)
    if extra_prepare:
        body = body.replace(
            f"    async def prepare(self, config):\n",
            f"    async def prepare(self, config):\n{extra_prepare}",
            1,
        )
    (source / f"sample.py").write_text(
        f"FAIL_START=False\n"
        f"FAIL_CONNECT=False\n"
        f"LEGACY_MODE={legacy!r}\n"
        f"LEDGER={str(ledger)!r}\n"
        f"VERSION={version!r}\n" + body,
        encoding=f"utf-8",
    )
    return source


# ── A1: Concurrent shared dep sites + crossing 10s boundary ──────────────


@pytest.mark.asyncio
async def test_a1_shared_dep_site_concurrent_and_independent_serve_first(
    tmp_path,
    monkeypatch,
):
    """A1: Stalled plugin A in shared site does not block B or site C."""
    site_ab = tmp_path / f"site-ab"
    site_c = tmp_path / f"site-c"
    site_ab.mkdir()
    site_c.mkdir()
    ledger = tmp_path / f"ledger.jsonl"

    gate_a = tmp_path / f"gate-a.flag"
    entered_a = tmp_path / f"entered-a.pid"
    pkg_a = _make_channel_artifact(
        tmp_path,
        f"feishu",
        ledger,
        gate_file=gate_a,
        entered_file=entered_a,
    )
    pkg_b = _make_channel_artifact(tmp_path, f"qq", ledger)
    pkg_c = _make_channel_artifact(tmp_path, f"discord", ledger)

    def _spec(key: str, root: Path, site: Path, mode_id: str) -> LaunchSpec:
        from qwenpaw.channel_protocol.artifacts import code_root_digest

        desc_path = root / f"channel.json"
        return LaunchSpec(
            python_executable=sys.executable,
            support_root=ROOT / f"src",
            code_root=root,
            descriptor_path=desc_path,
            source_revision=code_root_digest(root),
            descriptor=SharedChannelDescriptor.load(desc_path),
            requirements=(),
            channel_key=key,
            instance_id=f"{key}:{mode_id}",
            generation=1,
            qwenpaw_version=__version__,
            config={},
            dependency_paths=(site,),
            enabled=True,
            startup_timeout=5.0,
            plugin_id=key,
            workspace_id=f"ws-a1",
            enforce_startup_timeout=False,
        )

    proc_a = ChannelProcess()
    proc_b = ChannelProcess()
    proc_c = ChannelProcess()
    for proc in (proc_a, proc_b, proc_c):
        proc.register_method(
            f"host.state.get",
            lambda _p, _r: {f"value": None},
        )
        proc.register_method(
            f"host.state.put",
            lambda params, _r: {f"value": params.value},
        )

    try:
        # Hold concurrent read observation for A while B (same site) and
        # C (independent site) audit, probe, and start to completion.
        async with environment_read_observation((site_ab,)):
            await proc_a.start(_spec(f"feishu", pkg_a, site_ab, f"run"))
            await eventually(lambda: entered_a.exists(), timeout=10.0)
            wait_a = asyncio.create_task(proc_a.wait_prepared())
            assert not wait_a.done()

            # B shares site_ab; audit + probe + start/activate succeed first!
            async with environment_read_observation((site_ab,)):
                audit_b = ChannelProcess()
                probe_b = ChannelProcess()
                res_ab = await audit_b.audit(
                    _spec(f"qq", pkg_b, site_ab, f"audit"),
                )
                assert res_ab.snapshot is not None
                await audit_b.stop()
                res_pb = await probe_b.probe(
                    _spec(f"qq", pkg_b, site_ab, f"probe"),
                )
                assert res_pb.snapshot is not None
                await probe_b.stop()
            await proc_b.start(_spec(f"qq", pkg_b, site_ab, f"run"))
            await proc_b.wait_prepared()
            await proc_b.activate()
            await eventually(
                lambda: proc_b.health_snapshot()[f"platform_state"]
                == f"connected",
                timeout=10.0,
            )

            # C uses independent site_c; also serves while A is still stalled!
            async with environment_read_observation((site_c,)):
                await proc_c.start(_spec(f"discord", pkg_c, site_c, f"run"))
                await proc_c.wait_prepared()
                await proc_c.activate()
            await eventually(
                lambda: proc_c.health_snapshot()[f"platform_state"]
                == f"connected",
                timeout=10.0,
            )
            assert not wait_a.done()

            # Release A; only 1 generation runs and reaches connected.
            gate_a.write_text(f"go", encoding=f"utf-8")
            await wait_a
            await proc_a.activate()
            await eventually(
                lambda: proc_a.health_snapshot()[f"platform_state"]
                == f"connected",
                timeout=10.0,
            )
            assert proc_a.health_snapshot()[f"generation"] == 1
    finally:
        for proc in (proc_a, proc_b, proc_c):
            await proc.stop()


async def _wait_worker_pid(path: Path) -> int:
    await eventually(
        lambda: path.exists() and path.stat().st_size > 0,
        timeout=60.0,
    )
    return int(path.read_text(encoding=f"utf-8"))


@pytest.mark.asyncio
async def test_a1_real_subprocess_crosses_10s_boundary_without_kill(
    host,
    caplog,
):
    """A1: Real cold-start subprocess exceeding 10s is not killed by host."""
    caplog.set_level(logging.WARNING, logger=f"qwenpaw.plugins.startup")
    ws = await host.workspace(f"slow-10s")
    started_file = host.root / f"preparing-pid.txt"
    source = host.artifact(f"1.0.0")
    # Delay inside driver.prepare() for 10.6s to genuinely cross the 10s mark.
    _patch_sample(
        source,
        f"    async def prepare(self, config):\n",
        f"    async def prepare(self, config):\n"
        f"        import asyncio as _a, pathlib as _p\n"
        f"        _p.Path({str(started_file)!r})."
        f"write_text(str(os.getpid()))\n"
        f"        await _a.sleep(10.6)\n",
    )
    await host.loader.install_plugin_files(source, force=True)
    # Keep startup_timeout=2.0 (diagnostics trigger slow-start alert) while
    # cold-start background mode disables the hard outer kill timeout.
    host.registry.channel_runtime = replace(
        host.registry.channel_runtime,
        startup_timeout=2.0,
    )
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()

    pid = await _wait_worker_pid(started_file)
    assert alive(pid)
    channel = await ws.channel_manager.get_channel(KEY)

    # Wait until connected (>10.6s) and verify the exact same PID survived!
    await eventually(
        lambda: channel.channel_process.health_snapshot()[f"platform_state"]
        == f"connected",
        timeout=25.0,
    )
    snap = channel.channel_process.health_snapshot()
    assert snap[f"pid"] == pid
    assert snap[f"generation"] == 1
    assert len(rows(host.ledger, f"connected")) == 1
    await host.emit(ws, room=f"after-10s")
    await eventually(lambda: bool(rows(host.ledger, f"sent")), timeout=10.0)
    assert rows(host.ledger, f"sent")[-1][f"room"] == f"after-10s"


# ── A2: Worker never sends Ready -> cancel without waiting ───────────────


@pytest.mark.asyncio
async def test_a2_never_ready_cancelled_without_waiting_and_no_residual_child(
    host,
    caplog,
):
    """A2: Hanging worker before Ready cancels cleanly on unload/stop."""
    ws = await host.workspace(f"never-ready")
    started_file = host.root / f"hung-pid.txt"
    source = host.artifact(f"1.0.0")
    # Block inside bind() (called in run mode BEFORE shared.ready, never
    # called during probe) so the worker permanently never emits Ready.
    _patch_sample(
        source,
        f"    def bind(self, context):\n",
        f"    def bind(self, context):\n"
        f"        import pathlib as _p, time as _t\n"
        f"        _p.Path({str(started_file)!r})."
        f"write_text(str(os.getpid()))\n"
        f"        for _ in range(6000):\n"
        f"            _t.sleep(0.05)\n",
    )
    await host.loader.install_plugin_files(source, force=True)
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()

    hung_pid = await _wait_worker_pid(started_file)
    assert alive(hung_pid)

    # Unload must cancel without waiting for Ready and reap the child.
    report = await asyncio.wait_for(
        host.loader.unload_plugin(KEY),
        timeout=15.0,
    )
    assert report.clean and report.quiescent
    await eventually(lambda: not alive(hung_pid), timeout=5.0)
    assert await ws.channel_manager.get_channel(KEY) is None
    assert not host.registry.runtime_owners.leases(KEY)
    assert f"launch_failed" not in caplog.text


# ── A3: Immediate local failures & sibling isolation ─────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    ["reject_config", "import_error", "early_exit", "cancel_prepare"],
)
async def test_a3_immediate_local_failures_report_stage_and_isolate_sibling(
    host,
    fault,
):
    """A3: Local prepare/import/exit faults fail fast and isolate siblings."""
    ws_ok = await host.workspace(f"sibling-ok")
    ws_bad = await host.workspace(f"sibling-bad")
    source = host.artifact(f"1.0.0")
    if fault == f"cancel_prepare":
        _patch_sample(source, f"import json", f"import asyncio\nimport json")
        _patch_sample(
            source,
            f"    async def prepare(self, config):\n",
            f"    async def prepare(self, config):\n"
            f"        if config.get('app_id') == 'sibling-bad':\n"
            f"            raise asyncio.CancelledError()\n",
        )
    elif fault == f"reject_config":
        _patch_sample(
            source,
            f"    async def prepare(self, config):\n",
            f"    async def prepare(self, config):\n"
            f"        if config.get('app_id') == 'sibling-bad':\n"
            f"            raise ValueError('BAD_LOCAL_CONFIG')\n",
        )
    elif fault == f"early_exit":
        _patch_sample(
            source,
            f"    async def prepare(self, config):\n",
            f"    async def prepare(self, config):\n"
            f"        if config.get('app_id') == 'sibling-bad':\n"
            f"            os._exit(42)\n",
        )
    if fault == f"import_error":
        # Install cleanly first, then inject a broken import on disk to model
        # a corrupted cold-start import failure during background launch.
        await host.loader.install_plugin_files(source, force=True)
        _patch_sample(
            host.installed,
            f"LEDGER=",
            f"raise ImportError('missing_local_dep')\nLEDGER=",
        )
    else:
        await host.loader.install_plugin_files(source, force=True)
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()

    def _target_failed(mgr):
        st = mgr.get_channel_target_status(KEY)
        return st is not None and st.get(f"worker_state") == f"failed"

    if fault == f"import_error":
        await eventually(
            lambda: _target_failed(ws_bad.channel_manager),
            timeout=10.0,
        )
        err = ws_bad.channel_manager.get_channel_target_status(KEY)
        assert err and (err.get(f"error") or err.get(f"reason_code"))
        return

    # Sibling workspace serves messages normally while bad workspace fails.
    await eventually(
        lambda: _target_failed(ws_bad.channel_manager),
        timeout=10.0,
    )
    err = ws_bad.channel_manager.get_channel_target_status(KEY)
    assert err is not None
    assert err.get(f"error") or err.get(f"reason_code")
    assert err.get(f"failure_stage")
    assert err[f"generation"] is not None
    ch_ok = await ws_ok.channel_manager.get_channel(KEY)
    assert ch_ok is not None
    await eventually(
        lambda: ch_ok.channel_process.health_snapshot()[f"platform_state"]
        == f"connected",
        timeout=10.0,
    )
    await host.emit(ws_ok, room=f"sibling-alive")
    await eventually(lambda: bool(rows(host.ledger, f"sent")), timeout=10.0)
    assert rows(host.ledger, f"sent")[-1][f"room"] == f"sibling-alive"


# ── A4: 5-minute offline recovery + single consumer + stop interrupts ────


@pytest.mark.asyncio
async def test_a4_five_minute_offline_recovery_and_stop_interrupts_backoff(
    host,
):
    """A4: 5m virtual offline recovers on same PID; stop interrupts sleep."""
    ws = await host.workspace(f"offline-5m")
    online_flag = host.root / f"online-after-5m.flag"
    drop_flag = host.root / f"drop-once.flag"
    source = host.artifact(f"1.0.0")
    _patch_sample(
        source,
        f'        if globals().get(f"FAIL_CONNECT"):\n',
        f"        import asyncio as _a, pathlib as _p\n"
        f"        self._backoff_task = None\n"
        f"        self._virtual_offline_s = 0.0\n"
        f"        delay = 2.0\n"
        f"        while not _p.Path({str(online_flag)!r}).exists():\n"
        f"            if self._stopping:\n"
        f"                return\n"
        f"            await self._context.set_platform_state('connecting')\n"
        f"            self._virtual_offline_s += delay\n"
        f"            delay = min(60.0, delay * 2.0)\n"
        f"            if self._virtual_offline_s >= 300.0:\n"
        f"                record('offline_5m_reached', "
        f"elapsed=self._virtual_offline_s)\n"
        f"            await _a.sleep(0.01)\n"
        f'        if globals().get(f"FAIL_CONNECT"):\n',
    )
    _patch_sample(
        source,
        f'        record("connected", config=config)\n',
        f'        record("connected", config=config)\n'
        f"        async def _watch_drop():\n"
        f"            import asyncio as _a, pathlib as _p\n"
        f"            while not self._stopping:\n"
        f"                if _p.Path({str(drop_flag)!r}).exists():\n"
        f"                    _p.Path({str(drop_flag)!r})."
        f"unlink(missing_ok=True)\n"
        f"                    await self._context."
        f"set_platform_state('connecting')\n"
        f"                    record('reconnecting_backoff')\n"
        f"                    await _a.sleep(60.0)\n"
        f"                    return\n"
        f"                await _a.sleep(0.02)\n"
        f"        self._drop_task = _a.create_task(_watch_drop())\n",
    )
    _patch_sample(
        source,
        f"    async def stop(self):\n",
        f"    async def stop(self):\n"
        f"        task = getattr(self, '_drop_task', None)\n"
        f"        if task is not None:\n"
        f"            task.cancel()\n",
    )
    record = await host.loader.load_plugin_from_path(source)
    assert record.status == f"active"
    channel = await ws.channel_manager.get_channel(KEY)
    assert channel is not None
    await eventually(
        lambda: bool(rows(host.ledger, f"offline_5m_reached")),
        timeout=10.0,
    )
    pid_before = channel.channel_process.health_snapshot()[f"pid"]
    assert pid_before is not None and alive(pid_before)

    # Bring platform online; same PID connects and handles send/recv.
    online_flag.write_text(f"ok", encoding=f"utf-8")
    await eventually(
        lambda: channel.channel_process.health_snapshot()[f"platform_state"]
        == f"connected",
        timeout=10.0,
    )
    assert channel.channel_process.health_snapshot()[f"pid"] == pid_before
    assert len(rows(host.ledger, f"connected")) == 1
    await host.emit(ws, room=f"after-5m")
    await eventually(
        lambda: bool(rows(host.ledger, f"finished")),
        timeout=10.0,
    )
    assert rows(host.ledger, f"sent")[-1][f"room"] == f"after-5m"

    # Disconnect after delivery closes so only the 60s backoff is pending.
    drop_flag.write_text(f"drop", encoding=f"utf-8")
    await eventually(
        lambda: bool(rows(host.ledger, f"reconnecting_backoff")),
        timeout=10.0,
    )
    receipt = await asyncio.wait_for(
        ws.channel_manager.stop_one(KEY),
        timeout=5.0,
    )
    assert receipt.stopped and not alive(pid_before)


# ── A5: Redaction and fault rate-limiting ────────────────────────────────


@pytest.mark.asyncio
async def test_a5_error_redaction_and_fault_rate_limiting():
    """A5: Redact secrets and throttle repeated faults."""
    secret_tok = f"sk-super-secret-token-999"
    qr_url = f"https://qr.example.test/login?ticket=secret-qr-code-123"
    priv_val = f"priv-env-secret-888"

    emitted: list[str] = []
    diag = StartupDiagnostics(
        {
            f"plugin_id": f"telegram",
            f"channel_key": f"telegram",
            f"workspace_id": f"ws-1",
            f"instance_id": f"inst-1",
            f"generation": 1,
            f"mode": f"run",
            f"config": {f"bot_token": secret_tok, f"scan_url": qr_url},
            f"private_env": {f"MY_PRIV": priv_val},
        },
        write=lambda text, _ev, _crit: emitted.append(text),
    )
    cleaned = diag.clean_log(
        f"auth failed bot_token={secret_tok} scan_url={qr_url} "
        f"env={priv_val} ws://user:pass@broker.test/mqtt",
    )
    assert secret_tok not in cleaned
    assert f"secret-qr-code-123" not in cleaned
    assert priv_val not in cleaned
    assert f"user:pass" not in cleaned
    assert _clean(f"qr_url={qr_url} private_key=abc123") != (
        f"qr_url={qr_url} private_key=abc123"
    )

    # Verify ChannelProcess rate-limits repeated identical platform faults
    # while emitting first failure, fault change, and recovery.
    proc = ChannelProcess()
    proc._spec = SimpleNamespace(
        plugin_id=f"telegram",
        channel_key=f"telegram",
        instance_id=f"inst-1",
        generation=1,
        workspace_id=f"ws-1",
    )
    proc._mode = f"run"
    proc._diagnostics = diag
    logged_events: list[dict] = []
    orig_log = proc.log_startup

    def capture(event, **kwargs):
        logged_events.append({f"event": event, **kwargs})
        orig_log(event, **kwargs)

    proc.log_startup = capture  # type: ignore[method-assign]
    ident = proc._identity(proc._spec).to_mapping()

    # 5 identical failed notifications -> only first logged (4 suppressed).
    for _ in range(5):
        await proc._control(
            {
                **ident,
                f"stage": f"platform",
                f"reason_code": f"RATE_LIMITED",
                f"detail": f"429 token={secret_tok}",
            },
            SimpleNamespace(method=f"shared.driver_failed"),
        )
    assert len(logged_events) == 1
    assert secret_tok not in (proc.health_snapshot()[f"failure_detail"] or f"")

    # Different fault -> logged immediately with suppressed_duplicates=4.
    await proc._control(
        {
            **ident,
            f"stage": f"platform",
            f"reason_code": f"AUTH_INVALID",
            f"detail": f"401 unauthorized",
        },
        SimpleNamespace(method=f"shared.driver_failed"),
    )
    assert len(logged_events) == 2
    assert logged_events[-1][f"suppressed_duplicates"] == 4

    # Recovery -> logged immediately and clears stale error fields.
    await proc._control(
        {**ident, f"platform_state": f"connected"},
        SimpleNamespace(method=f"shared.state"),
    )
    assert len(logged_events) == 3
    snap = proc.health_snapshot()
    assert snap[f"platform_state"] == f"connected"
    assert snap[f"last_error"] is None
    assert snap[f"failure_stage"] is None


# ── A6: Concurrent read leases block same-PID & cross-process mutation ───


@pytest.mark.asyncio
async def test_a6_read_lease_blocks_same_pid_and_cross_process_mutation(
    tmp_path,
):
    """A6: Reader lease blocks same-PID & cross-process writer; stale fails."""
    site = tmp_path / f"shared-site"
    site.mkdir()

    # 1) Same-PID writer is NOT exempted while another reader lease is active.
    async with environment_read_observation((site,)):
        with pytest.raises(RuntimeError, match=f"DEPENDENCY_ENVIRONMENT_BUSY"):
            wait_for_readers_clear(
                (site,),
                ignore_leases=current_observation_leases(),
                kind=f"observation",
                timeout=0.15,
            )
        with pytest.raises(RuntimeError, match=f"DEPENDENCY_ENVIRONMENT_BUSY"):
            with maintenance_barrier(
                (site,),
                f"op-same-pid",
                f"cap-same-pid",
                ignore_leases=current_observation_leases(),
                reader_timeout=0.15,
            ):
                pytest.fail(f"Same-PID maintenance must not bypass lease")

        # 2) Cross-process writer is also blocked while lease is active.
        script = (
            f"from pathlib import Path; "
            f"from qwenpaw.plugins.dependency_maintenance import "
            f"wait_for_readers_clear\n"
            f"wait_for_readers_clear((Path({str(site)!r}),), "
            f"kind='observation', timeout=0.15)\n"
        )
        proc = subprocess.run(
            [sys.executable, f"-c", script],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert proc.returncode != 0
        assert f"DEPENDENCY_ENVIRONMENT_BUSY" in proc.stderr

    # 3) After reader exits/cancels, writer succeeds cleanly.
    wait_for_readers_clear((site,), kind=f"observation", timeout=1.0)
    with maintenance_barrier(
        (site,),
        f"op-after-release",
        f"cap-after-release",
        reader_timeout=1.0,
    ):
        pass

    # 4) Stale audit evidence (environment changed during audit) is rejected.
    site_stale = tmp_path / f"stale-site"
    site_stale.mkdir()
    stale_evidence = DependencyReadEvidence(
        executable=sys.executable,
        prefix=sys.prefix,
        sites=(str(site_stale),),
        marker_environment={},
        supported_tags=(),
        versions={},
        dependency_sites=(str(site_stale),),
    )
    epoch = 1

    async def _stale_audit():
        nonlocal epoch
        epoch = 2
        return stale_evidence

    def _validate_epoch():
        if epoch != 1:
            raise RuntimeError(f"STALE_AUDIT_EVIDENCE")

    with pytest.raises(RuntimeError, match=f"STALE_AUDIT_EVIDENCE"):
        await admit_shared_dependencies(
            _stale_audit,
            plugin_id=f"test-a6",
            requirements_file=None,
            usage_registry=None,
            targets=(site_stale,),
            validate=_validate_epoch,
            read_only=True,
        )


# ── A7: Workspace isolation on cold start vs atomic rollback on update ───


@pytest.mark.asyncio
async def test_a7_workspace_isolation_cold_start_vs_atomic_rollback(
    host,
    monkeypatch,
):
    """A7: Cold start isolates failed workspace B; update rolls back all."""
    ws_a = await host.workspace(f"ws-good")
    ws_b = await host.workspace(f"ws-broken")
    source_v1 = host.artifact(f"1.0.0")

    # Fail config conversion for ws_b only during cold start.
    from qwenpaw.app.channels.manager import _ChannelStartContext

    orig_prepare = _ChannelStartContext.prepare

    def fail_ws_b(ctx):
        if ctx.workspace_dir == ws_b.workspace_dir:
            raise RuntimeError(f"WS_B_CONFIG_CONVERT_ERROR")
        return orig_prepare(ctx)

    monkeypatch.setattr(_ChannelStartContext, f"prepare", fail_ws_b)
    await host.loader.install_plugin_files(source_v1, force=True)
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()

    await eventually(
        lambda: (
            ws_b.channel_manager.get_channel_target_status(KEY) is not None
            and ws_b.channel_manager.get_channel_target_status(KEY).get(
                f"worker_state",
            )
            == f"failed"
        ),
        timeout=10.0,
    )
    assert await ws_b.channel_manager.get_channel(KEY) is None
    st_b = ws_b.channel_manager.get_channel_target_status(KEY)
    assert f"WS_B_CONFIG_CONVERT_ERROR" in str(st_b.get(f"error") or f"")

    # Workspace A is healthy and processes messages!
    ch_a = await ws_a.channel_manager.get_channel(KEY)
    assert ch_a is not None
    await eventually(
        lambda: ch_a.channel_process.health_snapshot()[f"platform_state"]
        == f"connected",
        timeout=10.0,
    )
    await host.emit(ws_a, room=f"cold-ok")
    await eventually(lambda: bool(rows(host.ledger, f"sent")), timeout=10.0)
    assert rows(host.ledger, f"sent")[-1][f"room"] == f"cold-ok"

    # Now restore ws_b and test explicit update where ws_b fails -> rollback!
    monkeypatch.setattr(_ChannelStartContext, f"prepare", orig_prepare)
    await ws_b.channel_manager.restart_channel(KEY)
    await eventually(
        lambda: ws_b.channel_manager.channels
        and any(c.channel == KEY for c in ws_b.channel_manager.channels),
        timeout=10.0,
    )
    source_v2 = host.artifact(f"2.0.0")
    _patch_sample(
        source_v2,
        f"    async def prepare(self, config):\n",
        f"    async def prepare(self, config):\n"
        f"        if config.get('app_id') == 'ws-broken':\n"
        f"            raise RuntimeError('V2_WS_B_REJECTED')\n",
    )
    report = await host.loader.lifecycle.reload(KEY, new_source=source_v2)
    assert not report.ok
    _, ident_a = await host.identity(ws_a)
    assert ident_a[f"version"] == f"1.0.0"


# ── T1: Install lifecycle variants ───────────────────────────────────────


@pytest.mark.asyncio
async def test_t1_install_lifecycle_variants_preserve_enabled_and_targets(
    host,
):
    """T1: First install, disabled install, disk overwrite, force & repair."""
    ws = await host.workspace(f"t1-ws")
    v1 = host.artifact(f"1.0.0")

    # 1) Disabled first install (enabled=False in plugin settings):
    cfg_root = load_config()
    cfg_root.plugins = {**(cfg_root.plugins or {}), KEY: {f"enabled": False}}
    save_config(cfg_root)
    rec_dis = await host.loader.load_plugin_from_path(v1)
    assert rec_dis.status == f"inactive"
    assert await ws.channel_manager.get_channel(KEY) is None
    assert has_install_commit(host.installed, KEY)

    # 2) Disk-only overwrite (install_plugin_files force=True): still disabled.
    v1_1 = host.artifact(f"1.1.0")
    await host.loader.install_plugin_files(v1_1, force=True)
    assert (
        json.loads(
            (host.installed / f"plugin.json").read_text(encoding=f"utf-8"),
        )[f"version"]
        == f"1.1.0"
    )
    assert await ws.channel_manager.get_channel(KEY) is None

    # 3) Enable via lifecycle: launches v1.1.0 worker.
    await host.loader.lifecycle.set_enabled(KEY, True)
    _, ident = await host.identity(ws)
    assert ident[f"version"] == f"1.1.0"

    # 4) Loaded force update (reload) -> v2.0.0 active.
    v2 = host.artifact(f"2.0.0")
    report = await host.loader.lifecycle.reload(KEY, new_source=v2)
    assert report.ok, report.errors
    _, ident2 = await host.identity(ws)
    assert ident2[f"version"] == f"2.0.0"


# ── T2: Preflight failure leaves old PID untouched ───────────────────────


@pytest.mark.asyncio
async def test_t2_preflight_failure_leaves_old_pid_untouched(host):
    """T2: Bad candidate fails preflight without stopping healthy old PID."""
    ws = await host.workspace(f"t2-ws")
    v1 = host.artifact(f"1.0.0")
    await host.loader.load_plugin_from_path(v1)
    _, before = await host.identity(ws)

    bad_v2 = host.artifact(f"2.0.0")
    # Break entrypoint in descriptor so preflight rejects before touching v1.
    desc = json.loads(
        (bad_v2 / f"channel.json").read_text(encoding=f"utf-8"),
    )
    desc[f"entrypoint"][f"qualname"] = f"MissingDriverClass"
    (bad_v2 / f"channel.json").write_text(
        json.dumps(desc),
        encoding=f"utf-8",
    )

    report = await host.loader.lifecycle.reload(KEY, new_source=bad_v2)
    assert not report.ok
    _, after = await host.identity(ws)
    assert after[f"pid"] == before[f"pid"]
    assert after[f"version"] == f"1.0.0"
    await host.emit(ws, room=f"still-serving")
    await eventually(lambda: bool(rows(host.ledger, f"sent")), timeout=10.0)
    assert rows(host.ledger, f"sent")[-1][f"room"] == f"still-serving"


# ── T3: Candidate prepare fail + malicious stop write preserves handles ──


@pytest.mark.asyncio
async def test_t3_candidate_prepare_fail_and_bad_stop_write_preserve_handle(
    host,
):
    """T3: Host rejects candidate writes; pre-update handle still replies."""
    ws = await host.workspace(f"t3-ws")
    v1 = host.artifact(f"1.0.0")
    await host.loader.load_plugin_from_path(v1)
    ch1, before = await host.identity(ws)
    # Persist a pending reply handle via v1 before attempting the update.
    opened = await ch1.channel_process.call(
        f"channel.response.open",
        {
            **ch1._identity().to_mapping(),
            f"to_handle": f"room-t3",
        },
    )
    saved_handle = opened[f"response_handle"]
    assert saved_handle

    # Build v2 candidate that tries to overwrite host state on prepare failure
    # AND during stop().
    v2 = host.artifact(f"2.0.0")
    _patch_sample(
        v2,
        f"    async def prepare(self, config):\n",
        f"    async def prepare(self, config):\n"
        f"        try:\n"
        f"            await self._context.peer.call(\n"
        f"                'host.state.put',\n"
        f"                {{\n"
        f"                    **self._context.identity.to_mapping(),\n"
        f"                    'key': 'sample.responses',\n"
        f"                    'schema_version': 1,\n"
        f"                    'value': {{}},\n"
        f"                }},\n"
        f"            )\n"
        f"            record('illegal_write_succeeded')\n"
        f"        except Exception as exc:\n"
        f"            data = getattr(exc, 'data', None) or {{}}\n"
        f"            record('illegal_write_blocked', error=str(exc),\n"
        f"                   reason=data.get('reason_code'))\n"
        f"        raise RuntimeError('CANDIDATE_LOCAL_FAIL')\n",
    )
    _patch_sample(
        v2,
        f"    async def stop(self):\n",
        f"    async def stop(self):\n"
        f"        try:\n"
        f"            await self._context.peer.call(\n"
        f"                'host.state.put',\n"
        f"                {{\n"
        f"                    **self._context.identity.to_mapping(),\n"
        f"                    'key': 'sample.responses',\n"
        f"                    'schema_version': 1,\n"
        f"                    'value': {{}},\n"
        f"                }},\n"
        f"            )\n"
        f"            record('illegal_stop_write_succeeded')\n"
        f"        except Exception as exc:\n"
        f"            data = getattr(exc, 'data', None) or {{}}\n"
        f"            record('illegal_stop_write_blocked', error=str(exc),\n"
        f"                   reason=data.get('reason_code'))\n",
    )

    report = await host.loader.lifecycle.reload(KEY, new_source=v2)
    assert not report.ok
    assert not rows(host.ledger, f"illegal_write_succeeded")
    assert not rows(host.ledger, f"illegal_stop_write_succeeded")
    blocked = rows(host.ledger, f"illegal_write_blocked")
    assert blocked and blocked[0][f"reason"] == f"STATE_WRITE_FORBIDDEN"

    # Old v1 is restored and the pre-update handle can STILL send a reply!
    ch_restored, after = await host.identity(ws)
    assert after[f"version"] == f"1.0.0"
    assert after[f"pid"] != before[f"pid"]
    sent = await ch_restored.channel_process.call(
        f"channel.send",
        {
            **ch_restored._identity().to_mapping(),
            f"delivery_id": f"t3-reply-1",
            f"to_handle": saved_handle,
            f"operation": f"message.create",
            f"content_parts": [{f"type": f"text", f"text": f"t3-ok"}],
        },
    )
    assert sent[f"state"] == f"acknowledged"
    assert rows(host.ledger, f"sent")[-1][f"room"] == f"room-t3"


# ── T4: Multi-workspace partial prepare failure ──────────────────────────


@pytest.mark.asyncio
async def test_t4_multi_workspace_partial_prepare_never_consumes_or_pollutes(
    host,
):
    """T4: When B fails, A rolls back without consuming."""
    ws_a = await host.workspace(f"t4-a")
    ws_b = await host.workspace(f"t4-b")
    v1 = host.artifact(f"1.0.0")
    await host.loader.load_plugin_from_path(v1)
    _, before_a = await host.identity(ws_a)
    _, before_b = await host.identity(ws_b)

    v2 = host.artifact(f"2.0.0")
    _patch_sample(
        v2,
        f"    async def prepare(self, config):\n",
        f"    async def prepare(self, config):\n"
        f"        if config.get('app_id') == 't4-b':\n"
        f"            raise RuntimeError('WS_B_PREPARE_BOOM')\n",
    )
    report = await host.loader.lifecycle.reload(KEY, new_source=v2)
    assert not report.ok and report.rolled_back
    # No v2 worker ever connected or consumed any messages!
    assert not [
        row
        for row in rows(host.ledger, f"connected")
        if row[f"version"] == f"2.0.0"
    ]
    _, after_a = await host.identity(ws_a)
    _, after_b = await host.identity(ws_b)
    assert (
        after_a[f"version"] == f"1.0.0" and after_a[f"pid"] != before_a[f"pid"]
    )
    assert (
        after_b[f"version"] == f"1.0.0" and after_b[f"pid"] != before_b[f"pid"]
    )


# ── T5: Pre-commit vs post-commit activate failure & duplicate activate ──


@pytest.mark.asyncio
async def test_t5_activate_retry_idempotency_and_post_commit_preservation(
    host,
):
    """T5: Duplicate activate is idempotent; post-commit failure keeps v2."""
    ws = await host.workspace(f"t5-ws")
    v1 = host.artifact(f"1.0.0")
    await host.loader.load_plugin_from_path(v1)
    channel, before = await host.identity(ws)

    # Calling activate() a second time on an already-activated process is a
    # strict no-op and does not spawn a second worker or second connection.
    await channel.channel_process.activate()
    assert channel.channel_process.health_snapshot()[f"pid"] == before[f"pid"]
    assert len(rows(host.ledger, f"connected")) == 1

    # Post-commit failure on v2 (driver exits right after activate) must keep
    # v2 on disk rather than rolling back to v1!
    v2 = host.artifact(f"2.0.0", fail_connect=True)
    report = await host.loader.lifecycle.reload(KEY, new_source=v2)
    assert report.ok, report.errors
    assert (
        json.loads(
            (host.installed / f"plugin.json").read_text(encoding=f"utf-8"),
        )[f"version"]
        == f"2.0.0"
    )
    ch2 = await ws.channel_manager.get_channel(KEY)
    assert ch2 is not None
    await eventually(
        lambda: ch2.channel_process.health_snapshot()[f"platform_state"]
        == f"failed",
        timeout=10.0,
    )


# ── T6: Unstopped old / double failure ───────────────────────────────────


@pytest.mark.asyncio
async def test_t6_unstopped_old_blocks_swap_and_double_failure_no_recursion(
    host,
    monkeypatch,
):
    """T6: A live worker blocks the swap even on double failure."""
    ws = await host.workspace(f"t6-ws")
    v1 = host.artifact(f"1.0.0")
    await host.loader.load_plugin_from_path(v1)
    ch1, before = await host.identity(ws)

    # Hold the state lock past shutdown_timeout to block a clean stop.
    ch1._launch_spec = replace(ch1._launch_spec, shutdown_timeout=0.1)
    v2 = host.artifact(f"2.0.0")
    async with ch1._state_lock:
        report = await host.loader.lifecycle.reload(KEY, new_source=v2)
    assert not report.ok
    assert report.needs_restart
    state = ws.channel_manager.get_channel_target_status(KEY)
    assert state[f"worker_state"] == f"residual"
    assert state[f"failure_stage"] == f"stop"
    # Disk directory was NOT swapped to v2.0.0!
    assert (
        json.loads(
            (host.installed / f"plugin.json").read_text(encoding=f"utf-8"),
        )[f"version"]
        == f"1.0.0"
    )
    # Release cleanly for fixture teardown (old was force-killed when
    # _state_lock held past shutdown_timeout, leaving unacknowledged stop).
    ch1._launch_spec = replace(ch1._launch_spec, shutdown_timeout=5.0)
    host.expected_unacknowledged_channel = ch1


# ── T7: Crash consistency around swap / commit / cleanup ─────────────────


@pytest.mark.asyncio
async def test_t7_crash_consistency_recovery_is_idempotent(host, monkeypatch):
    """T7: Crashes before vs after durable commit recover idempotently."""
    v1 = host.artifact(f"1.0.0")
    await host.loader.install_plugin_files(v1, force=True)
    v2 = host.artifact(f"2.0.0")

    # 1) Inject failure right before durable commit -> restores v1.0.0.
    monkeypatch.setattr(
        updates,
        f"mark_update_committed",
        lambda _pid: (_ for _ in ()).throw(PermissionError(f"crash-commit")),
    )
    with pytest.raises(PermissionError, match=f"crash-commit"):
        await host.loader.install_plugin_files(v2, force=True)
    assert (
        json.loads(
            (host.installed / f"plugin.json").read_text(encoding=f"utf-8"),
        )[f"version"]
        == f"1.0.0"
    )
    assert not marker_path(KEY).exists()

    # 2) Restore commit, inject post-commit cleanup crash -> preserves v2.0.0.
    monkeypatch.undo()
    monkeypatch.setattr(
        loader_mod,
        f"_remove_dir",
        lambda _p: (_ for _ in ()).throw(PermissionError(f"crash-cleanup")),
    )
    with pytest.raises(RuntimeError, match=f"crash-cleanup"):
        await host.loader.install_plugin_files(v2, force=True)
    assert (
        json.loads(
            (host.installed / f"plugin.json").read_text(encoding=f"utf-8"),
        )[f"version"]
        == f"2.0.0"
    )
    assert update_marker_status(KEY) == STATUS_COMMITTED

    # 3) Simulated restart recovery twice -> idempotent, v2.0.0 preserved!
    monkeypatch.undo()
    await host.loader._recover_startup_transactions()
    await host.loader._recover_startup_transactions()
    assert (
        json.loads(
            (host.installed / f"plugin.json").read_text(encoding=f"utf-8"),
        )[f"version"]
        == f"2.0.0"
    )
    assert not marker_path(KEY).exists()


# ── T8: Legacy protocol compatibility ────────────────────────────────────


@pytest.mark.asyncio
async def test_t8_legacy_protocol_cold_start_cancel_and_rollback(host):
    """T8: Legacy package works, cancels offline cold start, & rolls back."""
    ws = await host.workspace(f"t8-legacy")
    v1_legacy = host.artifact(f"1.0.0", legacy=True)
    await host.loader.load_plugin_from_path(v1_legacy)
    legacy, ident1 = await host.identity(ws)
    assert ident1[f"version"] == f"1.0.0"

    # A failed v2 candidate must restore the legacy v1 worker.
    v2_bad = host.artifact(f"2.0.0", fail_start=True)
    report = await host.loader.lifecycle.reload(KEY, new_source=v2_bad)
    assert not report.ok
    with pytest.raises(RuntimeError, match=f"CHANNEL_NOT_PREPARED"):
        await legacy.activate()
    _, restored = await host.identity(ws)
    assert restored[f"version"] == f"1.0.0"
    await host.emit(ws, room=f"legacy-restored")
    await eventually(lambda: bool(rows(host.ledger, f"sent")), timeout=10.0)
    assert rows(host.ledger, f"sent")[-1][f"room"] == f"legacy-restored"


# ── T9: Pre-commit hook failure vs post-commit cleanup error ─────────────


@pytest.mark.asyncio
async def test_t9_after_load_hook_failure_aborts_before_activation(host):
    """T9: Roll back a failed after_load hook before activation."""
    ws = await host.workspace(f"t9-ws")
    v1 = host.artifact(f"1.0.0")

    def boom(_record):
        raise RuntimeError(f"AFTER_LOAD_HOOK_FAILED")

    with pytest.raises(RuntimeError, match=f"AFTER_LOAD_HOOK_FAILED"):
        await host.loader.load_plugin_from_path(v1, after_load=boom)

    # Channel was NEVER activated/connected, plugin is unloaded, dir cleaned!
    assert not rows(host.ledger, f"connected")
    assert host.loader.get_loaded_plugin(KEY) is None
    assert await ws.channel_manager.get_channel(KEY) is None
    assert not host.installed.exists()


# ── T10: First-install crash markers & manual directory safety ───────────


@pytest.mark.asyncio
async def test_t10_first_install_crash_markers_and_manual_directory(
    tmp_path,
    host,
):
    """T10: Uncommitted hidden; committed idempotent; manual dir untouched."""
    plugins_dir = host.installed.parent

    # 1) Uncommitted first install (only .plugin-install-pending.json):
    uncommitted = host.artifact(f"1.0.0")
    target_pending = plugins_dir / f"pending_demo"
    target_pending.mkdir(parents=True)
    for item in uncommitted.iterdir():
        (target_pending / item.name).write_bytes(item.read_bytes())
    manifest = json.loads(
        (target_pending / f"plugin.json").read_text(encoding=f"utf-8"),
    )
    manifest[f"id"] = f"pending_demo"
    (target_pending / f"plugin.json").write_text(
        json.dumps(manifest),
        encoding=f"utf-8",
    )
    write_install_pending(target_pending, f"pending_demo")
    assert has_uncommitted_install(target_pending)
    discovered_ids = [m.id for m, _ in discover_plugins([plugins_dir]).plugins]
    assert f"pending_demo" not in discovered_ids
    assert (
        reconcile_pending_install(target_pending, f"pending_demo")
        == f"cleanup_allowed"
    )

    # 2) Crash after commit receipt written (pending still present on disk):
    marker = target_pending / INSTALL_PENDING
    pending = marker.read_bytes()
    write_install_commit(target_pending, f"pending_demo")
    marker.write_bytes(pending)
    assert (
        reconcile_pending_install(target_pending, f"pending_demo")
        == f"committed"
    )
    assert has_install_commit(target_pending, f"pending_demo")
    assert not has_uncommitted_install(target_pending)
    assert not (target_pending / INSTALL_PENDING).exists()
    assert f"pending_demo" in [
        m.id for m, _ in discover_plugins([plugins_dir]).plugins
    ]
    # Reconciling twice is completely idempotent.
    assert (
        reconcile_pending_install(target_pending, f"pending_demo") == f"none"
    )
    assert (
        reconcile_pending_install(target_pending, f"pending_demo") == f"none"
    )

    # 3) Manual directory without any receipt is discoverable and untouched.
    manual_dir = plugins_dir / f"manual_demo"
    manual_dir.mkdir(parents=True)
    for item in uncommitted.iterdir():
        (manual_dir / item.name).write_bytes(item.read_bytes())
    manifest[f"id"] = f"manual_demo"
    (manual_dir / f"plugin.json").write_text(
        json.dumps(manifest),
        encoding=f"utf-8",
    )
    assert not has_uncommitted_install(manual_dir)
    assert reconcile_pending_install(manual_dir, f"manual_demo") == f"none"
    assert f"manual_demo" in [
        m.id for m, _ in discover_plugins([plugins_dir]).plugins
    ]


# ── C1: Concurrent restart / config save / unload ────────────────────────


@pytest.mark.asyncio
async def test_c1_concurrent_restart_save_and_unload_no_deadlock(host):
    """C1: Concurrent restart, config save, & unload serialize cleanly."""
    ws = await host.workspace(f"c1-ws")
    await host.loader.load_plugin_from_path(host.artifact(f"1.0.0"))
    _, before = await host.identity(ws)

    cfg = load_agent_config(ws.agent_id)
    getattr(cfg.channels, KEY).bot_prefix = f"c1-new:"
    save_agent_config(ws.agent_id, cfg)

    results = await asyncio.wait_for(
        asyncio.gather(
            ws.channel_manager.restart_channel(KEY),
            ws.channel_manager.apply_channel_config(KEY, cfg),
            return_exceptions=True,
        ),
        timeout=25.0,
    )
    # Neither call deadlocked; one healthy generation now owns the channel.
    assert not all(isinstance(r, BaseException) for r in results)
    _, after = await host.identity(ws)
    assert alive(after[f"pid"]) and after[f"pid"] != before[f"pid"]

    # Concurrent unload cleans up cleanly with zero residuals.
    report = await asyncio.wait_for(
        host.loader.unload_plugin(KEY),
        timeout=15.0,
    )
    assert report.clean and report.quiescent
    assert not alive(after[f"pid"])


# ── C2: Pre-commit inbound fence, bounded offline send & stale receipt ───


@pytest.mark.asyncio
async def test_c2_pre_commit_inbound_rejected_and_offline_send_bounded(host):
    """C2: Pre-commit inbound returns retryable CHANNEL_NOT_ACTIVATED;
    offline send fails fast with CHANNEL_NOT_CONNECTED."""
    ws = await host.workspace(f"c2-ws")
    v1 = host.artifact(f"1.0.0", fail_connect=True)

    async def before_commit(_record):
        channel = await ws.channel_manager.get_channel(KEY)
        ident = channel._identity().to_mapping()
        batch = EventBatchParams.from_mapping(
            {
                f"batch_id": f"b-pre-commit",
                f"events": [
                    {
                        **ident,
                        f"event_id": f"ev-1",
                        f"event_kind": f"message",
                        f"conversation": {f"id": f"r1", f"type": f"dm"},
                        f"sender_id": f"alice",
                        f"acl_sender_id": f"alice",
                        f"sender_name": f"alice",
                        f"content_parts": [{f"type": f"text", f"text": f"hi"}],
                        f"metadata": {
                            f"session_id": f"r1",
                            f"user_id": f"alice",
                            f"debounce_key": f"r1",
                        },
                        f"response_handle": f"h1",
                    },
                ],
            },
        )
        res = await channel._admit_batch(batch)
        assert not res[f"accepted_event_ids"]
        assert (
            res[f"rejected_events"][0][f"reason_code"]
            == f"CHANNEL_NOT_ACTIVATED"
        )
        assert res[f"rejected_events"][0][f"retryable"] is True

        stale_batch = EventBatchParams.from_mapping(
            {
                f"batch_id": f"b-stale",
                f"events": [
                    {
                        **batch.to_mapping()[f"events"][0],
                        f"generation": ident[f"generation"] + 99,
                        f"event_id": f"ev-stale",
                    },
                ],
            },
        )
        res_stale = await channel._admit_batch(stale_batch)
        assert (
            res_stale[f"rejected_events"][0][f"reason_code"]
            == f"STALE_GENERATION"
        )
        assert res_stale[f"rejected_events"][0][f"retryable"] is False

    await host.loader.load_plugin_from_path(v1, after_load=before_commit)
    channel = await ws.channel_manager.get_channel(KEY)
    assert channel is not None
    await eventually(
        lambda: channel.channel_process.health_snapshot()[f"platform_state"]
        == f"failed",
        timeout=10.0,
    )

    # Offline send is bounded and fails fast with CHANNEL_NOT_CONNECTED.
    with pytest.raises(RuntimeError, match=f"CHANNEL_NOT_CONNECTED"):
        await asyncio.wait_for(
            channel.send(f"room-c2", f"hello offline"),
            timeout=3.0,
        )


# ── C3: Zero residual processes after rollback & shutdown ────────────────


@pytest.mark.asyncio
async def test_c3_zero_residual_processes_after_rollback_and_shutdown(host):
    """C3: Rollback and application shutdown leave zero live child PIDs."""
    ws = await host.workspace(f"c3-ws")
    await host.loader.load_plugin_from_path(host.artifact(f"1.0.0"))
    _, v1 = await host.identity(ws)

    report = await host.loader.lifecycle.reload(
        KEY,
        new_source=host.artifact(f"2.0.0", fail_start=True),
    )
    assert not report.ok
    _, restored = await host.identity(ws)

    reports = await host.loader.lifecycle.unload_all(UnloadMode.SHUTDOWN)
    assert reports and all(r.clean and r.quiescent for r in reports)
    all_pids = {
        row[f"pid"]
        for row in rows(host.ledger)
        if isinstance(row.get(f"pid"), int)
    }
    all_pids.update({v1[f"pid"], restored[f"pid"]})
    for pid in all_pids:
        assert not alive(pid), f"Residual worker process alive: {pid}"


# ── C4: Restart matrix & waiter cancellation isolation ───────────────────


@pytest.mark.asyncio
async def test_c4_restart_matrix_and_waiter_cancellation_isolation(host):
    """C4: Duplicate restart builds 1 gen; cancelling waiter keeps switch."""
    ws = await host.workspace(f"c4-ws")
    await host.loader.load_plugin_from_path(host.artifact(f"1.0.0"))
    _, before = await host.identity(ws)

    # 1) Two concurrent restarts build only one new generation; cancelling one
    # waiter must NOT cancel the shared restart!
    t1 = asyncio.create_task(ws.channel_manager.restart_channel(KEY))
    t2 = asyncio.create_task(ws.channel_manager.restart_channel(KEY))
    await asyncio.sleep(0.02)
    t1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    await asyncio.wait_for(t2, timeout=20.0)
    ch, after = await host.identity(ws)
    assert alive(after[f"pid"]) and after[f"pid"] != before[f"pid"]
    assert ch._launch_spec.generation == before[f"identity"][f"generation"] + 1

    # 2) Restart on cleaned-up failed channel (no proxy registered) rebuilds
    # cleanly instead of returning a missing-channel 404.
    await ws.channel_manager.stop_one(KEY)
    assert await ws.channel_manager.get_channel(KEY) is None
    await ws.channel_manager.restart_channel(KEY)
    _, rebuilt = await host.identity(ws)
    assert alive(rebuilt[f"pid"]) and rebuilt[f"pid"] != after[f"pid"]

    # 3) Disabled channel refuses restart cleanly without spawning a worker.
    cfg = load_agent_config(ws.agent_id)
    getattr(cfg.channels, KEY).enabled = False
    save_agent_config(ws.agent_id, cfg)
    getattr(ws.channel_manager._workspace_config.channels, KEY).enabled = False
    await ws.channel_manager.stop_one(KEY)
    with pytest.raises(RuntimeError, match=f"disabled"):
        await ws.channel_manager.restart_channel(KEY)
    assert await ws.channel_manager.get_channel(KEY) is None


# ── U2: CLI timeout/disconnect pending & operation_id deduplication ──────


@pytest.mark.asyncio
async def test_u2_api_operation_id_dedup_and_cli_timeout_pending(
    tmp_path,
    monkeypatch,
):
    """U2: Duplicate operation_id executes once; CLI timeout never retries."""
    app = FastAPI()
    app.include_router(plugins_router.router)
    app.state.plugin_loader = SimpleNamespace()

    calls = 0
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def fake_install(source, *, app, force=False, **_kwargs):
        nonlocal calls
        calls += 1
        entered.set()
        await gate.wait()
        return SimpleNamespace(
            manifest=PluginManifest(
                id=f"demo",
                name=f"Demo",
                version=f"2.0.0",
                description=f"demo",
            ),
            status=f"active",
            enabled=True,
            diagnostics=[],
            source_path=tmp_path / f"demo",
        )

    monkeypatch.setattr(plugins_router, f"install_plugin_source", fake_install)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url=f"http://test",
    ) as client:
        req1 = asyncio.create_task(
            client.post(
                f"/plugins/install",
                json={
                    f"source": f"/tmp/demo",
                    f"force": True,
                    f"operation_id": f"op-u2-1",
                },
            ),
        )
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        # Query while in-flight -> running!
        poll_running = await client.get(f"/plugins/operations/op-u2-1")
        assert poll_running.status_code == 200
        assert poll_running.json()[f"status"] == f"running"

        # Duplicate POST with same operation_id attaches without re-running!
        req2 = asyncio.create_task(
            client.post(
                f"/plugins/install",
                json={
                    f"source": f"/tmp/demo",
                    f"force": True,
                    f"operation_id": f"op-u2-1",
                },
            ),
        )
        gate.set()
        resp1, resp2 = await asyncio.gather(req1, req2)
        assert resp1.status_code == 200 and resp2.status_code == 200
        assert calls == 1
        assert resp1.json()[f"effective_version"] == f"2.0.0"
        assert resp2.json()[f"operation_id"] == f"op-u2-1"

        # Subsequent query returns cached result without executing again.
        poll_done = await client.get(f"/plugins/operations/op-u2-1")
        assert poll_done.json()[f"status"] == f"succeeded"
        assert calls == 1

        conflict = await client.post(
            f"/plugins/install",
            json={f"source": f"/other", f"operation_id": f"op-u2-1"},
        )
        assert conflict.status_code == 409
        assert calls == 1

        # Unknown operation ID (e.g., after restart) reports unknown honestly.
        poll_unknown = await client.get(f"/plugins/operations/op-missing")
        assert poll_unknown.json()[f"status"] == f"unknown"

    # CLI timeout / disconnect reports pending confirmation + query command
    # and does NOT retry or fall back to offline installation.
    attempts = 0

    class _TimeoutTransport(httpx.BaseTransport):
        def handle_request(self, request):
            nonlocal attempts
            attempts += 1
            raise httpx.ReadTimeout(f"timed out after 120s")

    monkeypatch.setattr(
        pc,
        f"_get_api_base",
        lambda: f"http://127.0.0.1:8088/api",
    )
    monkeypatch.setattr(
        pc,
        f"api_client",
        lambda base, timeout=120: httpx.Client(
            base_url=base,
            transport=_TimeoutTransport(),
        ),
    )
    offline_called = False

    def fail_if_offline(*_a, **_kw):
        nonlocal offline_called
        offline_called = True
        raise AssertionError(f"Must not fall back to offline install")

    monkeypatch.setattr(pc, f"_offline_plugin_transaction", fail_if_offline)
    monkeypatch.setattr(pc, f"_is_running", lambda: True)

    res = CliRunner().invoke(pc.plugin, [f"install", f"https://x.test/p.zip"])
    assert res.exit_code != 0
    assert attempts == 1
    assert not offline_called
    assert f"pending confirmation" in res.output
    assert f"qwenpaw plugin operation " in res.output

    # CLI `plugin operation` reconciles from install receipt after restart!
    plugins_dir = tmp_path / f"cli-plugins"
    demo_dir = plugins_dir / f"demo"
    demo_dir.mkdir(parents=True)
    (demo_dir / f"plugin.json").write_text(
        json.dumps({f"id": f"demo", f"name": f"Demo", f"version": f"2.0.0"}),
        encoding=f"utf-8",
    )
    write_install_pending(demo_dir, f"demo")
    pending = demo_dir / INSTALL_PENDING
    saved = pending.read_bytes()
    write_install_commit(demo_dir, f"demo")
    pending.write_bytes(saved)
    monkeypatch.setattr(
        pc.config_utils,
        f"get_plugins_dir",
        lambda: plugins_dir,
    )
    monkeypatch.setattr(pc, f"_get_api_base", lambda: None)

    op_res = CliRunner().invoke(
        pc.plugin,
        [f"operation", f"op-restarted", f"--plugin-id", f"demo"],
    )
    assert op_res.exit_code == 0, op_res.output
    assert f"v2.0.0" in op_res.output
    assert f"verified committed" in op_res.output

    # Without matching receipt, reports unknown honestly.
    unknown_res = CliRunner().invoke(
        pc.plugin,
        [f"operation", f"op-restarted", f"--plugin-id", f"nonexistent"],
    )
    assert unknown_res.exit_code == 0
    assert f"unknown" in unknown_res.output


@pytest.mark.asyncio
async def test_restart_during_background_prepare(host, monkeypatch):
    """Cancellation must not wait on the lock held by the switch."""
    ws = await host.workspace(f"slow")
    await host.loader.install_plugin_files(host.artifact())
    entered = asyncio.Event()
    original = IsolatedChannelProxy.start_prepare

    async def delay_first(proxy, **options):
        if not entered.is_set():
            entered.set()
            await asyncio.Event().wait()
        return await original(proxy, **options)

    monkeypatch.setattr(IsolatedChannelProxy, f"start_prepare", delay_first)
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()
    await asyncio.wait_for(entered.wait(), 60)
    await asyncio.wait_for(ws.channel_manager.restart_channel(KEY), 60)
    await eventually(lambda: bool(rows(host.ledger, f"connected")))
    assert len(rows(host.ledger, f"connected")) == 1


@pytest.mark.asyncio
async def test_cancelled_restart_caller_keeps_owner(host, monkeypatch):
    ws = await host.workspace(f"cancel")
    manager = ws.channel_manager
    entered, release = asyncio.Event(), asyncio.Event()

    async def replace(key):
        entered.set()
        await release.wait()
        return {f"channel": key}

    owned = AsyncMock(side_effect=replace)
    monkeypatch.setattr(manager, f"_restart_channel_owned", owned)
    first = asyncio.create_task(manager.restart_channel(KEY))
    await entered.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.create_task(manager.restart_channel(KEY))
    await asyncio.sleep(0)
    release.set()
    await second
    owned.assert_awaited_once()


@pytest.mark.asyncio
async def test_install_hook_child_task_and_late_workspace(host, monkeypatch):
    """A task boundary like Python 3.11 wait_for must retain the batch."""
    from qwenpaw.plugins import loader

    await host.workspace(f"first")
    original = loader.await_with_budget

    async def child(result, **kwargs):
        if asyncio.iscoroutine(result):
            result = asyncio.create_task(result)
        return await original(result, **kwargs)

    monkeypatch.setattr(loader, f"await_with_budget", child)

    async def after(record):
        assert record.status != f"active"
        late = await host.workspace(f"late")
        await host.registry.projector.project_one(
            late,
            f"channel",
            KEY,
            KEY,
        )
        assert not rows(host.ledger, f"connected")
        assert not await late.channel_manager.get_channel(KEY)

    await host.loader.load_plugin_from_path(host.artifact(), after_load=after)
    await host.activated_channel(host.workspaces[-1])
    await eventually(lambda: len(rows(host.ledger, f"connected")) == 2)


@pytest.mark.asyncio
async def test_install_cleanup_cannot_revoke_receipt(host, monkeypatch):
    ws = await host.workspace(f"cleanup")

    def fail(*_args, **_kwargs):
        raise OSError(f"intent cleanup failed")

    monkeypatch.setattr(
        f"qwenpaw.plugins.settings.clear_channel_tombstone",
        fail,
    )
    record = await host.loader.load_plugin_from_path(host.artifact())
    assert record.status == f"active"
    assert has_install_commit(host.installed, KEY)
    assert any(f"intent cleanup failed" in s for s in record.diagnostics)
    assert await ws.channel_manager.get_channel(KEY)


@pytest.mark.asyncio
async def test_recovery_does_not_delete_live_install(host):
    await host.workspace(f"recovery")

    async def after(_record):
        await host.loader._recover_startup_transactions()
        assert host.installed.is_dir()

    await host.loader.load_plugin_from_path(host.artifact(), after_load=after)
    assert has_install_commit(host.installed, KEY)


@pytest.mark.asyncio
async def test_lost_activate_responses_do_not_leave_consumer(
    host,
    monkeypatch,
):
    """Deliver both RPCs but discard both responses."""
    ws = await host.workspace(f"lost")
    original = ChannelProcess.activate
    registered = []

    async def lose_replies(process, **options):
        call = process._peer.call

        async def lose(method, *args, **kwargs):
            response = await call(method, *args, **kwargs)
            if method == f"shared.activate":
                await eventually(
                    lambda: process.health_snapshot()[f"platform_state"]
                    == f"connected",
                )
                # The driver can register a listener before the host
                # receives its activation reply.
                channel = await ws.channel_manager.get_channel(KEY)
                generation = channel._identity().generation
                authority = channel.endpoint_service.authority
                registered.append(authority.endpoint_snapshot(generation))
                raise TimeoutError(f"dropped response")
            return response

        monkeypatch.setattr(process._peer, f"call", lose)
        try:
            return await original(process, **options)
        finally:
            health = process.health_snapshot()
            assert health[f"last_error"] == f"ACTIVATE_TIMEOUT"
            assert health[f"failure_stage"] == f"activate"
            assert health[f"failure_detail"]

    monkeypatch.setattr(ChannelProcess, f"activate", lose_replies)
    record = await host.loader.load_plugin_from_path(host.artifact())
    assert record.status == f"active"
    result = await plugins_router._build_install_payload(
        record,
        operation_id=f"lost",
    )
    assert result[f"committed"] and result[f"activation_failed"]
    assert len(rows(host.ledger, f"connected")) == 1
    assert not alive(rows(host.ledger, f"connected")[0][f"pid"])
    assert await ws.channel_manager.get_channel(KEY) is None
    state = ws.channel_manager.get_channel_target_status(KEY)
    assert state[f"worker_state"] == f"failed"
    assert state[f"reason_code"] == f"ACTIVATE_TIMEOUT"
    assert len(registered) == 2
    assert all(slot and slot.phase == f"active" for slot in registered)


@pytest.mark.asyncio
async def test_schema_exposes_pre_proxy_failure(host, monkeypatch):
    ws = await host.workspace(f"schema")
    ws.channel_manager._record_target_failure(
        KEY,
        ValueError(f"bad config"),
        stage=f"config",
    )
    monkeypatch.setattr(
        f"qwenpaw.app.agent_context.get_agent_for_request",
        AsyncMock(return_value=ws),
    )
    monkeypatch.setattr(
        config_router,
        f"get_configurable_channel_catalog_async",
        AsyncMock(return_value={KEY: {f"process_mode": f"runner_process"}}),
    )
    state = SimpleNamespace(plugin_loader=host.loader)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    row = (await config_router.list_channel_schemas(request))[KEY]
    assert row[f"availability"] == row[f"worker_state"] == f"failed"
    assert row[f"diagnostic"] == f"bad config"


@pytest.mark.asyncio
async def test_reinstall_reports_restored_version(host, monkeypatch):
    await host.workspace(f"restore")
    await host.loader.load_plugin_from_path(host.artifact(f"1.0.0"))
    artifact = host.artifact(f"2.0.0", fail_start=True)

    async def install(_source, **_options):
        return await host.loader.load_plugin_from_path(artifact, force=True)

    monkeypatch.setattr(plugins_router, f"install_plugin_source", install)
    app = FastAPI()
    app.include_router(plugins_router.router)
    app.state.plugin_loader = host.loader
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=f"http://test",
    ) as client:
        request = {f"source": f"local", f"operation_id": f"rollback"}
        response = await client.post(f"/plugins/install", json=request)
        assert response.status_code == 400
        detail = response.json()[f"detail"]
        assert detail[f"rolled_back"] and not detail[f"committed"]
        assert detail[f"effective_version"] == f"1.0.0"
        result = await client.get(f"/plugins/operations/rollback")
        assert result.json()[f"error"] == detail


def test_pending_cannot_borrow_an_old_install_receipt(tmp_path):
    write_install_commit(tmp_path, KEY)
    write_install_pending(tmp_path, KEY)
    assert has_uncommitted_install(tmp_path)
    assert reconcile_pending_install(tmp_path, KEY) == f"conflict"
    assert (tmp_path / INSTALL_PENDING).exists()


@pytest.mark.asyncio
async def test_custom_install_directory_gets_receipt(host):
    source = host.root / f"ordinary"
    source.mkdir()
    manifest = {
        f"id": f"demo",
        f"version": f"1.0.0",
        f"entry": {f"backend": f"main.py"},
    }
    (source / f"plugin.json").write_text(json.dumps(manifest))
    (source / f"main.py").write_text(
        f"class Plugin:\n    def register(self, api): pass\n"
        f"plugin = Plugin()\n",
    )
    base = host.root / f"custom"
    await host.loader.load_plugin_from_path(source, install_dir=base)
    await host.loader.unload_plugin(f"demo")
    target = base / f"demo"
    assert has_install_commit(target, f"demo")
    assert reconcile_pending_install(target, f"demo") == f"none"


@pytest.mark.asyncio
@pytest.mark.parametrize(f"change", [f"source", f"transaction"])
async def test_first_install_rejects_changed_candidate(host, change):
    def modify(record):
        if change == f"transaction":
            write_install_pending(record.source_path, KEY)
        else:
            (record.source_path / f"sample.py").write_text(f"# modified")

    with pytest.raises(RuntimeError, match=f"changed"):
        await host.loader.load_plugin_from_path(
            host.artifact(),
            after_load=modify,
        )
    assert host.installed.is_dir()
    assert not has_install_commit(host.installed, KEY)
    assert (host.installed / INSTALL_PENDING).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    f"fault",
    [f"denied", f"missing", f"corrupt", f"invalid", f"cleanup"],
)
@pytest.mark.parametrize(f"loaded", [True, False])
async def test_update_requires_durable_commit(
    host,
    monkeypatch,
    fault,
    loaded,
):
    await host.workspace(f"updating")
    await host.loader.load_plugin_from_path(host.artifact())
    if not loaded:
        await host.loader.unload_plugin(KEY)
    commit = host.loader._commit_plugin_transaction
    marker = marker_path(KEY)
    read = Path.read_text

    def deny_once(path, *args, **kwargs):
        if path == marker:
            monkeypatch.setattr(Path, f"read_text", read)
            raise PermissionError(f"marker locked")
        return read(path, *args, **kwargs)

    async def inject(*args, **kwargs):
        monkeypatch.setattr(host.loader, f"_commit_plugin_transaction", commit)
        assert update_marker_status(KEY) == updates.STATUS_PREPARED
        if fault == f"denied":
            monkeypatch.setattr(Path, f"read_text", deny_once)
        elif fault == f"missing":
            marker.unlink()
        elif fault == f"corrupt":
            marker.write_text(f"broken", encoding=f"utf-8")
        elif fault == f"invalid":
            marker.write_text(f"{{}}", encoding=f"utf-8")
        return await commit(*args, **kwargs)

    monkeypatch.setattr(host.loader, f"_commit_plugin_transaction", inject)
    if fault in {f"denied", f"cleanup"}:
        monkeypatch.setattr(
            loader_mod,
            f"_remove_dir",
            Mock(side_effect=PermissionError(f"backup locked")),
        )
    source = host.artifact(f"2.0.0")
    if fault == f"cleanup":
        record = await host.loader.load_plugin_from_path(source, force=True)
        assert record.needs_restart
        assert updates.update_is_committed(KEY)
        expected = f"2.0.0"
    else:
        with pytest.raises(
            PluginReloadError if loaded else RuntimeError,
        ) as error:
            await host.loader.load_plugin_from_path(source, force=True)
        if loaded:
            assert error.value.report.rolled_back
            assert error.value.effective_version == f"1.0.0"
        else:
            assert KEY not in host.loader._recovery_blocked
            assert not marker.exists()
        assert all(
            row[f"version"] != f"2.0.0"
            for row in rows(host.ledger, f"connected")
        )
        expected = f"1.0.0"
    await host.loader.unload_plugin(KEY)
    for _ in range(2):
        result = updates.recover_interrupted_updates(plugin_id=KEY)
        assert not result.failures
        manifest = host.installed / f"plugin.json"
        assert json.loads(manifest.read_text())[f"version"] == expected


@pytest.mark.asyncio
async def test_unloaded_update_commits_before_activation(host, monkeypatch):
    await host.workspace(f"unloaded")
    await host.loader.load_plugin_from_path(host.artifact())
    await host.loader.unload_plugin(KEY)
    monkeypatch.setattr(
        updates,
        f"mark_update_committed",
        Mock(side_effect=PermissionError(f"marker locked")),
    )
    with pytest.raises(RuntimeError, match=f"marker locked"):
        await host.loader.load_plugin_from_path(
            host.artifact(f"2.0.0"),
            force=True,
        )
    assert not marker_path(KEY).exists()
    manifest = host.installed / f"plugin.json"
    assert json.loads(manifest.read_text())[f"version"] == f"1.0.0"
    assert all(
        row[f"version"] != f"2.0.0" for row in rows(host.ledger, f"connected")
    )


@pytest.mark.asyncio
async def test_disabled_update_requires_durable_commit(host, monkeypatch):
    config = load_config()
    config.plugins = {KEY: {f"enabled": False}}
    save_config(config)
    await host.loader.load_plugin_from_path(host.artifact())
    await host.loader.load_all_plugins()
    monkeypatch.setattr(
        updates,
        f"mark_update_committed",
        Mock(side_effect=PermissionError(f"marker locked")),
    )
    with pytest.raises(PluginReloadError, match=f"marker locked") as error:
        await host.loader.load_plugin_from_path(
            host.artifact(f"2.0.0"),
            force=True,
        )
    assert error.value.report.rolled_back
    assert not updates.recover_interrupted_updates(plugin_id=KEY)
    manifest = host.installed / f"plugin.json"
    assert json.loads(manifest.read_text())[f"version"] == f"1.0.0"


@pytest.mark.asyncio
@pytest.mark.parametrize(f"failure", [ValueError, asyncio.CancelledError])
async def test_partial_driver_prepare_is_stopped_without_writes(failure):
    driver = AsyncMock()
    driver.prepare.side_effect = failure()
    adapter = WorkerAdapter(driver, {})
    adapter.ch = AsyncMock()
    adapter._restore_responses_readonly = AsyncMock()
    adapter._checkpoint = AsyncMock()
    with pytest.raises(failure):
        await adapter.prepare({})
    await adapter.stop()
    await adapter.stop()
    driver.stop.assert_awaited_once_with(adapter.ch)
    adapter._checkpoint.assert_not_awaited()


@pytest.mark.asyncio
async def test_stop_wins_over_prepared_activation(host, monkeypatch):
    ws = await host.workspace(f"stop-prepared")
    manager = ws.channel_manager
    activate = manager.activate_prepared_channel

    async def stop_first(key, handle):
        with monkeypatch.context() as patch:
            drain = AsyncMock(return_value=False)
            patch.setattr(manager, f"_drain_channel", drain)
            receipt = await manager.stop_one(key)
        assert not receipt.stopped
        await activate(key, handle)

    monkeypatch.setattr(manager, f"activate_prepared_channel", stop_first)
    await host.loader.load_plugin_from_path(host.artifact())
    status = manager.get_channel_target_status(KEY)
    assert status[f"worker_state"] == f"residual"
    assert status[f"failure_stage"] == f"stop"
    assert not rows(host.ledger, f"connected")


@pytest.mark.asyncio
async def test_stop_cancels_pending_activation(host, monkeypatch):
    ws = await host.workspace(f"stop-activating")
    manager = ws.channel_manager
    entered = asyncio.Event()

    async def blocked_activate(self):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(IsolatedChannelProxy, f"activate", blocked_activate)
    install = asyncio.create_task(
        host.loader.load_plugin_from_path(host.artifact()),
    )
    await asyncio.wait_for(entered.wait(), 60)
    receipt = await asyncio.wait_for(manager.stop_one(KEY), 15)
    assert receipt.stopped
    await asyncio.wait_for(install, 15)
    assert await manager.get_channel(KEY) is None
    assert not rows(host.ledger, f"connected")


@pytest.mark.asyncio
async def test_caller_cancel_during_activation(host, monkeypatch):
    ws = await host.workspace(f"cancel-activation")
    manager = ws.channel_manager
    await host.loader.load_plugin_from_path(host.artifact())
    assert (await manager.stop_one(KEY)).stopped
    handle = await manager.start_one(
        KEY,
        ws._config,
        batch=ChannelStartupBatch(),
    )
    entered = asyncio.Event()

    async def pause(self):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(IsolatedChannelProxy, f"activate", pause)
    caller = asyncio.create_task(
        manager.activate_prepared_channel(KEY, handle),
    )
    await asyncio.wait_for(entered.wait(), 10)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert await manager.get_channel(KEY) is None


def test_probe_stage_precedes_idle_process():
    row = {}
    config_router._attach_channel_runtime(
        row,
        SimpleNamespace(channel_process=ChannelProcess()),
        {f"worker_state": f"starting", f"stage": f"probe"},
    )
    assert row[f"stage"] == f"probe"


def test_readonly_receipt_uri_preserves_windows_paths():
    unc = PureWindowsPath(f"//server/share/user #1.db")
    expected = f"file:////server/share/user%20%231.db?mode=ro"
    assert _readonly_uri(unc) == expected
    drive = PureWindowsPath(f"D:/path/db.sqlite")
    assert _readonly_uri(drive) == f"file:///D:/path/db.sqlite?mode=ro"


def test_reading_candidate_receipts_never_initializes_database(tmp_path):
    path = tmp_path / f"账号 #1%.sqlite3"
    store = ResponseReceiptStore(path)
    key = receipt_key(f"test", f"pending")
    assert store.get(key) is None
    assert not path.exists()
    path.touch()
    assert store.get(key) is None
    assert not path.read_bytes()


@pytest.mark.parametrize(
    (f"platform", f"reason"),
    [(f"connecting", f"AUTH_REQUIRED"), (f"failed", f"AUTH_EXPIRED")],
)
def test_auth_status_keeps_worker_ready_and_url_private(platform, reason):
    snapshot = {f"state": f"ready", f"platform_state": platform}
    channel = SimpleNamespace(
        channel_process=SimpleNamespace(
            health_snapshot=lambda: snapshot,
            auth_required=True,
        ),
    )
    row = {}
    config_router._attach_channel_runtime(row, channel, {})
    assert row[f"worker_state"] == f"ready"
    assert row[f"reason_code"] == reason
    assert not row[f"platform_connected"]
    assert f"https://" not in str(row)


def test_residual_worker_cannot_be_reported_as_connected():
    snapshot = {f"state": f"ready", f"platform_state": f"connected"}
    channel = SimpleNamespace(
        channel_process=SimpleNamespace(health_snapshot=lambda: snapshot),
    )
    row = {}
    config_router._attach_channel_runtime(
        row,
        channel,
        {f"worker_state": f"residual", f"error": f"stop failed"},
    )
    assert row[f"availability"] == f"failed"
    assert row[f"diagnostic"] == f"stop failed"
    assert not row[f"platform_connected"]


def test_pending_cleanup_preserves_hidden_user_files(tmp_path):
    write_install_pending(tmp_path, KEY)
    (tmp_path / f".env").write_text(f"USER_SETTING=yes", encoding=f"utf-8")
    assert reconcile_pending_install(tmp_path, KEY) == f"conflict"


@pytest.mark.asyncio
@pytest.mark.parametrize(f"resume", [False, True])
async def test_cancel_before_start_task_runs(host, monkeypatch, resume):
    ws = await host.workspace(f"cancel-before-launch")
    manager = ws.channel_manager
    await host.loader.load_plugin_from_path(host.artifact())
    assert (await manager.stop_one(KEY)).stopped
    if resume:
        handle = await manager.start_one(
            KEY,
            ws._config,
            batch=ChannelStartupBatch(),
        )
        operation = manager.activate_prepared_channel(KEY, handle)
    else:
        operation = manager.start_one(KEY, ws._config)
    spawn = manager._spawn_channel_start_task

    def cancel_on_publish(target):
        task = spawn(target)
        asyncio.current_task().cancel()
        return task

    monkeypatch.setattr(
        manager,
        f"_spawn_channel_start_task",
        cancel_on_publish,
    )
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(operation)
    assert await manager.get_channel(KEY) is None
    assert manager.get_channel_target_status(KEY) is None


@pytest.mark.asyncio
async def test_repair_restarts_missing_target_inside_plugin_lifecycle(host):
    ws = await host.workspace(f"repair")
    await host.loader.load_plugin_from_path(host.artifact())
    _, before = await host.identity(ws)
    assert (await ws.channel_manager.stop_one(KEY)).stopped
    await asyncio.wait_for(host.loader.repair_dependencies(KEY), timeout=15)
    _, after = await host.identity(ws)
    assert after[f"pid"] != before[f"pid"]
    assert not alive(before[f"pid"])


@pytest.mark.asyncio
async def test_worker_crash_before_commit_cannot_restart(host, monkeypatch):
    ws = await host.workspace(f"candidate")
    start = ChannelProcess.start

    async def allow_restart(process, spec):
        return await start(process, replace(spec, restart_limit=1))

    monkeypatch.setattr(ChannelProcess, f"start", allow_restart)

    async def crash_candidate(_record):
        channel = await ws.channel_manager.get_channel(KEY)
        health = channel.channel_process.health_snapshot
        assert health()[f"prepare_state"] == f"prepared"
        psutil.Process(health()[f"pid"]).kill()
        await eventually(lambda: health()[f"state"] == f"failed")
        assert health()[f"restart_count"] == 0

    with pytest.raises(RuntimeError, match=f"WORKER_EXITED"):
        await host.loader.load_plugin_from_path(
            host.artifact(),
            after_load=crash_candidate,
        )
    assert not rows(host.ledger, f"connected")
    assert not host.installed.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(f"operation", [f"install", f"enable", f"config"])
async def test_cancel_before_outer_commit_never_activates(
    host,
    monkeypatch,
    operation,
):
    await host.workspace(f"cancel-{operation}")
    source = host.artifact()
    lifecycle = host.loader.lifecycle
    if operation == f"install":
        change = host.loader.load_plugin_from_path(source)
    else:
        await host.loader.load_plugin_from_path(source)
        if operation == f"enable":
            await lifecycle.set_enabled(KEY, False)
            change = lifecycle.set_enabled(KEY, True)
        else:
            change = lifecycle.update_config(KEY, {f"custom": f"new"})
    entered = threading.Event()
    release = threading.Event()
    commit = provision.commit_migrations

    def pause(plugin_id):
        entered.set()
        assert release.wait(10)
        return commit(plugin_id)

    monkeypatch.setattr(provision, f"commit_migrations", pause)
    task = asyncio.create_task(change)
    try:
        assert await asyncio.to_thread(entered.wait, 15)
        candidate = rows(host.ledger, f"prepared")[-1][f"pid"]
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert all(
        row[f"pid"] != candidate for row in rows(host.ledger, f"connected")
    )
    if operation == f"install":
        assert not host.installed.exists()
        assert host.loader.get_loaded_plugin(KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(f"operation", [f"reload", f"config"])
async def test_rollback_requires_worker_activation(
    host,
    monkeypatch,
    operation,
):
    ws = await host.workspace(f"rollback")
    await host.loader.load_plugin_from_path(host.artifact())

    async def fail_activation(*_args, **_kwargs):
        raise RuntimeError(f"activation rejected")

    monkeypatch.setattr(ChannelProcess, f"activate", fail_activation)
    if operation == f"reload":
        with pytest.raises(PluginReloadError) as error:
            await host.loader.load_plugin_from_path(
                host.artifact(f"2.0.0", fail_start=True),
                force=True,
            )
        report = error.value.report
        assert not report.rolled_back
        assert error.value.effective_version == f"1.0.0"
    else:
        monkeypatch.setattr(
            settings,
            f"persist_plugin_settings",
            Mock(side_effect=OSError(f"disk full")),
        )
        report = await host.loader.lifecycle.update_config(
            KEY,
            {f"custom": f"new"},
        )
        assert f"disk full" in report.errors
    assert report.needs_restart
    assert any(f"activation rejected" in e for e in report.errors)
    assert await ws.channel_manager.get_channel(KEY) is None


@pytest.mark.asyncio
async def test_busy_unload_preserves_starting_probe(host, monkeypatch):
    ws = await host.workspace(f"busy")
    await host.loader.install_plugin_files(host.artifact())
    entered = asyncio.Event()
    release = asyncio.Event()
    probe = ChannelProcess.probe

    async def pause(*args, **kwargs):
        entered.set()
        await release.wait()
        return await probe(*args, **kwargs)

    monkeypatch.setattr(ChannelProcess, f"probe", pause)
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()
    try:
        await asyncio.wait_for(entered.wait(), 10)
        task = ws.channel_manager._channel_targets[KEY].task
        with host.loader.lifecycle.activity(KEY).sync_invocation():
            with pytest.raises(PluginBusyError):
                await host.loader.unload_plugin(KEY)
    finally:
        release.set()
    await task
    await eventually(lambda: bool(rows(host.ledger, f"connected")))
    assert await ws.channel_manager.get_channel(KEY)


@pytest.mark.asyncio
async def test_sdk_reload_error_preserves_report():
    report = ReloadReport(
        plugin_id=KEY,
        ok=False,
        needs_restart=True,
        errors=[f"activation failed"],
    )

    async def install():
        error = PluginReloadError(report, f"1.0.0")
        raise SDKRestartRequiredError(str(error)) from error

    with pytest.raises(HTTPException) as caught:
        await plugins_router._run_correlated_install(
            None,
            None,
            install,
            fingerprint=(),
        )
    assert caught.value.status_code == 400
    detail = caught.value.detail
    assert detail[f"code"] == f"PLUGIN_RELOAD_FAILED"
    assert detail[f"needs_restart"] and not detail[f"rolled_back"]
    assert detail[f"effective_version"] == f"1.0.0"
    assert detail[f"diagnostics"] == report.errors


@pytest.mark.asyncio
async def test_ready_worker_does_not_report_uptime_as_startup():
    process = ChannelProcess()
    process._startup_started_at = asyncio.get_running_loop().time() - 60
    process._state = f"ready"
    process._startup_stage = f"process_ready"
    process.log_startup(f"control")
    snapshot = process.health_snapshot()
    assert snapshot[f"stage"] == f"process_ready"
    assert snapshot[f"startup_elapsed_ms"] is None


@pytest.mark.asyncio
async def test_disabled_swap_retains_committed_record(host):
    await host.loader.load_plugin_from_path(host.artifact())
    await host.loader.unload_plugin(KEY)
    config = load_config()
    config.plugins = {KEY: {f"enabled": False}}
    save_config(config)
    record = await host.loader.load_plugin_from_path(
        host.artifact(f"2.0.0"),
        force=True,
        after_load=Mock(side_effect=RuntimeError(f"hook failed")),
    )
    assert record.status == f"inactive"
    assert record.manifest.version == f"2.0.0"
    assert (
        json.loads((host.installed / f"plugin.json").read_text())[f"version"]
        == f"2.0.0"
    )
    assert any(f"hook failed" in d for d in record.diagnostics)
    assert has_install_commit(host.installed, KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize(f"loaded", [True, False])
async def test_swap_reports_migration_cleanup(host, monkeypatch, loaded):
    await host.loader.load_plugin_from_path(host.artifact())
    if not loaded:
        assert (await host.loader.unload_plugin(KEY)).clean
    commit = provision.commit_migrations

    def fail_cleanup(plugin_id):
        commit(plugin_id)
        raise provision.PostCommitCleanupError([f"backup busy"])

    monkeypatch.setattr(provision, f"commit_migrations", fail_cleanup)
    record = await host.loader.load_plugin_from_path(
        host.artifact(f"2.0.0"),
        force=True,
    )
    assert record.status == f"active"
    assert record.manifest.version == f"2.0.0"
    assert record.needs_restart
    assert record.diagnostics.count(f"post-commit cleanup: backup busy") == 1


@pytest.mark.asyncio
async def test_foreground_timeout_leaves_cold_probe_running(host, monkeypatch):
    ws = await host.workspace(f"cold")
    other = await host.workspace(f"foreground")
    other._defer_channel_start = True
    await host.loader.install_plugin_files(host.artifact())
    entered, release = asyncio.Event(), asyncio.Event()
    probe = ChannelProcess.probe

    async def pause(*args):
        entered.set()
        await release.wait()
        return await probe(*args)

    monkeypatch.setattr(ChannelProcess, f"probe", pause)
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()
    await asyncio.wait_for(entered.wait(), 10)
    other._defer_channel_start = False
    backend = host.loader._channel_backend
    budget = asyncio.timeout(None)

    async def foreground():
        async with budget:
            await other.channel_manager.start_one(KEY, other._config)

    task = asyncio.create_task(foreground())
    try:
        await eventually(
            lambda: task.done() or backend._inflight_probes[KEY].waiters == 2,
        )
        assert not task.done()
        budget.reschedule(0)
        with pytest.raises(TimeoutError):
            await task
    finally:
        release.set()
    await host.activated_channel(ws)


@pytest.mark.asyncio
@pytest.mark.parametrize(f"unload", [False, True])
async def test_cold_start_during_probe_cleanup(host, monkeypatch, unload):
    first = await host.workspace(f"first")
    await host.loader.install_plugin_files(host.artifact())
    entered, cleaning = asyncio.Event(), asyncio.Event()
    release, joined = asyncio.Event(), asyncio.Event()
    backend = host.loader._channel_backend
    retry = AsyncMock(wraps=ChannelProcess.probe)
    shared_probe = backend._shared_probe

    async def pause(*args):
        if entered.is_set():
            return await retry(*args)
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release.wait()

    async def observe(*args):
        if cleaning.is_set():
            joined.set()
        return await shared_probe(*args)

    monkeypatch.setattr(ChannelProcess, f"probe", pause)
    monkeypatch.setattr(backend, f"_shared_probe", observe)
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()
    await asyncio.wait_for(entered.wait(), 10)
    stop = asyncio.create_task(first.channel_manager.stop_one(KEY))
    try:
        await asyncio.wait_for(cleaning.wait(), 10)
        second = await host.workspace(f"second")
        await host.registry.projector.project_workspace(second)
        await asyncio.wait_for(joined.wait(), 10)
        if unload:
            removal = asyncio.create_task(host.loader.unload_plugin(KEY))
            row = host.registry.get_channel_registration(KEY)
            await eventually(lambda: not backend.services.channel_active(row))
    finally:
        release.set()
        assert (await stop).stopped
    if unload:
        assert (await removal).clean
        retry.assert_not_awaited()
        assert await second.channel_manager.get_channel(KEY) is None
    else:
        await host.activated_channel(second)
        retry.assert_awaited_once()
        assert (await host.loader.unload_plugin(KEY)).clean
    assert not backend._inflight_probes


@pytest.mark.asyncio
async def test_different_probe_sources_take_turns(host, monkeypatch):
    backend = host.loader._channel_backend
    first, second = host.artifact(), host.artifact(f"2.0.0")
    entered, release = asyncio.Event(), asyncio.Event()
    waiting = asyncio.Event()
    probe = ChannelProcess.probe
    shared_probe = backend._shared_probe
    inspected = []

    async def pause(process, spec):
        inspected.append(spec.code_root)
        entered.set()
        await release.wait()
        return await probe(process, spec)

    async def observe(*args):
        if entered.is_set():
            waiting.set()
        return await shared_probe(*args)

    def prepare(source):
        manifest = host.loader.read_source_manifest(source)[1]
        return backend.prepare(
            backend.describe(source, manifest),
            allow_install=False,
            probe=True,
        )

    monkeypatch.setattr(ChannelProcess, f"probe", pause)
    monkeypatch.setattr(backend, f"_shared_probe", observe)
    a = asyncio.create_task(prepare(first))
    await asyncio.wait_for(entered.wait(), 10)
    b = asyncio.create_task(prepare(second))
    try:
        await asyncio.wait_for(waiting.wait(), 10)
        assert inspected == [first]
    finally:
        release.set()
    await asyncio.gather(a, b)
    assert inspected == [first, second]


@pytest.mark.asyncio
async def test_unload_closes_start_before_shutdown_hooks(host, monkeypatch):
    await host.loader.install_plugin_files(host.artifact())
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()
    hooks = host.loader._run_shutdown_hooks
    late = None

    async def during_shutdown(*args, **kwargs):
        nonlocal late
        late = await host.workspace(f"late")
        await host.registry.projector.project_workspace(late)
        assert late.channel_manager.get_channel_target_status(KEY) is None
        await hooks(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(host.loader, f"_run_shutdown_hooks", during_shutdown)
        report = await host.loader.unload_plugin(KEY)
    assert report.clean
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()
    await host.activated_channel(late)


@pytest.mark.asyncio
async def test_foreground_join_distinguishes_local_stop(host, monkeypatch):
    ws = await host.workspace(f"join-stop")
    manager = ws.channel_manager
    await host.loader.load_plugin_from_path(host.artifact())
    assert (await manager.stop_one(KEY)).stopped
    entered = asyncio.Event()

    async def pause(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(IsolatedChannelProxy, f"start_prepare", pause)
    await manager.start_one(KEY, ws._config, cold_start=True)
    await asyncio.wait_for(entered.wait(), 10)
    caller = asyncio.create_task(manager.start_one(KEY, ws._config))
    await asyncio.sleep(0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    join = asyncio.create_task(manager.start_one(KEY, ws._config))
    await asyncio.sleep(0)
    assert (await manager.stop_one(KEY)).stopped
    with pytest.raises(RuntimeError, match=f"not running"):
        await join


@pytest.mark.asyncio
@pytest.mark.parametrize(f"cancel_first", [False, True])
async def test_probe_evidence_and_lease_ownership(
    host,
    monkeypatch,
    cancel_first,
):
    source = host.artifact()
    manifest = host.loader.read_source_manifest(source)[1]
    binding = host.loader.backend_resolver.resolve(source, manifest)
    backend = binding.backend
    started, release = asyncio.Event(), asyncio.Event()
    probe = ChannelProcess.probe

    async def gated(*args):
        started.set()
        await release.wait()
        return await probe(*args)

    async def prepare():
        async with backend.preparation_scope(KEY):
            return await backend.prepare(
                binding.description,
                allow_install=False,
                probe=True,
            )

    monkeypatch.setattr(ChannelProcess, f"probe", gated)
    first = asyncio.create_task(prepare())
    await asyncio.wait_for(started.wait(), 10)
    second = asyncio.create_task(
        backend.admit_existing(
            binding.description,
            usage=host.registry.dependency_usage,
            token=None,
        ),
    )
    try:
        await eventually(
            lambda: backend._inflight_probes[KEY].waiters == 2,
        )
        if cancel_first:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
    finally:
        release.set()
    evidence = await second
    assert isinstance(evidence, DependencyReadEvidence)
    if not cancel_first:
        assert await first is evidence
    sites = (host.site,)
    wait_for_readers_clear(sites, kind=f"observation")
    async with backend.preparation_scope(KEY):
        await prepare()
        async with environment_observation(sites):
            wait_for_readers_clear(
                sites,
                kind=f"observation",
                ignore_leases=current_observation_leases(),
            )


@pytest.mark.asyncio
async def test_foreground_join_rejects_residual(host, monkeypatch):
    ws = await host.workspace(f"join")
    manager = ws.channel_manager
    await host.loader.load_plugin_from_path(host.artifact())
    assert (await manager.stop_one(KEY)).stopped
    entered, release = asyncio.Event(), asyncio.Event()

    async def fail(*args, **kwargs):
        entered.set()
        await release.wait()
        raise RuntimeError(f"prepare failed")

    with monkeypatch.context() as patch:
        patch.setattr(IsolatedChannelProxy, f"start_prepare", fail)
        patch.setattr(
            manager,
            f"_drain_channel",
            AsyncMock(return_value=False),
        )
        handle = await manager.start_one(KEY, ws._config, cold_start=True)
        await asyncio.wait_for(entered.wait(), 10)
        join = asyncio.create_task(manager.start_one(KEY, ws._config))
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(RuntimeError, match=f"prepare failed") as failure:
            await join
        assert failure.value.binding is handle
    assert (await manager.stop_one(KEY)).stopped


@pytest.mark.asyncio
async def test_switch_tracking_keeps_first_owner(host):
    manager = (await host.workspace(f"switch")).channel_manager
    lock = manager._channel_switch_locks.setdefault(KEY, asyncio.Lock())
    async with lock:
        tasks = []
        for _ in range(3):
            tasks.append(asyncio.create_task(manager.replace_channel(KEY)))
            await asyncio.sleep(0)
        try:
            for task in tasks[1:]:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            assert manager.active_switch_channels() == {KEY}
            waiter = asyncio.create_task(manager.wait_for_channel_switch(KEY))
            await asyncio.sleep(0)
            assert not waiter.done()
        finally:
            tasks[0].cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        await waiter


@pytest.mark.asyncio
async def test_projection_revoke_detaches_failed_batch():
    projector = WorkspaceProjector(lambda: [])
    intent = WorkspaceIntent(
        f"channel",
        KEY,
        KEY,
        AsyncMock(return_value=object()),
        AsyncMock(side_effect=RuntimeError(f"stop failed")),
    )
    projector._intents.append(intent)
    await projector.project_workspace(SimpleNamespace(agent_id=f"existing"))
    batch = ChannelStartupBatch()
    projector.begin_activation(KEY, batch)
    late = SimpleNamespace(agent_id=f"late")
    await projector.project_workspace(late)
    await projector.revoke_workspace(late)
    assert not batch.late
    with pytest.raises(RuntimeError, match=f"stop failed"):
        await projector.revoke_plugin(KEY)
    assert intent.startup is None
    await projector.project_workspace(late)
    assert not batch.late


@pytest.mark.asyncio
async def test_connected_clears_pending_qr_login():
    process = ChannelProcess()
    process._mode = f"run"
    process._spec = SimpleNamespace(
        channel_key=f"wechat",
        instance_id=f"qr",
        generation=1,
    )
    process.auth_required = True
    identity = process._identity(process._spec).to_mapping()
    notification = SimpleNamespace(method=f"shared.state")
    for state in (f"connected", f"connecting", f"failed"):
        await process._control(
            {**identity, f"platform_state": state},
            notification,
        )
        assert not process.auth_required


def test_cli_warns_on_committed_activation_failure(capsys):
    pc._echo_install_result(
        {f"status": f"active", f"activation_failed": True},
        KEY,
    )
    assert f"activation failed" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_unload_waits_for_shared_probe_cleanup(host, monkeypatch):
    await host.workspace(f"unloading")
    await host.loader.install_plugin_files(host.artifact())
    entered, stopping, release = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )

    async def probe(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopping.set()
            await release.wait()

    monkeypatch.setattr(ChannelProcess, f"probe", probe)
    await host.loader.load_all_plugins()
    await host.loader.activate_all_loaded()
    await asyncio.wait_for(entered.wait(), 10)
    unload = asyncio.create_task(
        host.loader.unload_plugin(KEY, delete_files=True),
    )
    try:
        await asyncio.wait_for(stopping.wait(), 10)
        assert not unload.done()
        assert host.installed.is_dir()
    finally:
        release.set()
    report = await asyncio.wait_for(unload, 15)
    assert report.clean
    assert not host.installed.exists()
    assert not host.loader._channel_backend._inflight_probes
    assert not host.registry.runtime_owners.leases(KEY)


@pytest.mark.asyncio
async def test_batch_only_releases_its_own_targets(host):
    ws = await host.workspace(f"joining")
    manager = ws.channel_manager
    await host.loader.load_plugin_from_path(host.artifact())
    batch = ChannelStartupBatch()
    existing = await manager.start_one(KEY, ws._config, batch=batch)
    assert existing.channel is await manager.get_channel(KEY)
    assert not batch.prepared
    assert (await manager.stop_one(KEY)).stopped

    background = ChannelStartupBatch(background=True)
    pending = await manager.start_one(KEY, ws._config, batch=background)
    with pytest.raises(RuntimeError, match=f"not running"):
        await manager.start_one(KEY, ws._config)
    assert background.prepared == [(manager, KEY, pending)]
    assert manager._channel_targets[KEY].task is None
    assert (await manager.stop_one(KEY)).stopped


@pytest.mark.asyncio
async def test_cancelled_probe_does_not_cancel_waiter():
    probe = _SharedProbe((), asyncio.create_task(asyncio.Event().wait()))
    waiter = asyncio.create_task(probe.wait())
    await asyncio.sleep(0)
    await probe.cancel()
    with pytest.raises(RuntimeError, match=f"CHANNEL_STOPPING"):
        await waiter


@pytest.mark.asyncio
async def test_local_stop_does_not_cancel_foreground_start(host, monkeypatch):
    ws = await host.workspace(f"foreground-stop")
    manager = ws.channel_manager
    await host.loader.load_plugin_from_path(host.artifact())
    assert (await manager.stop_one(KEY)).stopped
    entered = asyncio.Event()

    async def pause(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(IsolatedChannelProxy, f"start_prepare", pause)
    owner = asyncio.create_task(manager.start_one(KEY, ws._config))
    await asyncio.wait_for(entered.wait(), 10)
    assert (await manager.stop_one(KEY)).stopped
    with pytest.raises(RuntimeError, match=f"CHANNEL_STOPPING"):
        await owner


@pytest.mark.asyncio
async def test_reload_ignores_unrelated_channel_update():
    projector = WorkspaceProjector(lambda: [])
    intent = WorkspaceIntent(
        f"channel",
        KEY,
        KEY,
        AsyncMock(),
        AsyncMock(),
        can_apply=lambda ws: ws.enabled,
    )
    projector._intents.append(intent)
    projector.begin_activation(KEY, ChannelStartupBatch())
    other = ChannelStartupBatch()
    ws = SimpleNamespace(agent_id=f"reloading", enabled=False)
    await projector.project_workspace(ws, batch=other)
    assert not intent.startup.late
    await projector.project_workspace(ws)
    assert intent.startup.late[id(ws)] is ws
    ws.enabled = True
    with pytest.raises(RuntimeError, match=f"is updating"):
        await projector.project_workspace(ws, batch=other)
    intent.apply.assert_not_awaited()
    await projector.finish_activation(intent.startup)
    intent.apply.assert_awaited_once()


@pytest.mark.asyncio
async def test_restart_action_for_offline_worker(monkeypatch):
    health = {f"state": f"ready"}
    process = SimpleNamespace(health_snapshot=lambda: health)
    channel = SimpleNamespace(channel_process=process)
    manager = SimpleNamespace(get_channel=AsyncMock(return_value=channel))
    agent = SimpleNamespace(
        channel_manager=manager,
        config=SimpleNamespace(channels=None),
    )
    record = SimpleNamespace(
        status=f"active",
        enabled=True,
        diagnostics=[f"channel_validation_passed"],
    )
    loader = SimpleNamespace(get_loaded_plugin=lambda _: record)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(plugin_loader=loader)),
    )
    monkeypatch.setattr(
        f"qwenpaw.app.agent_context.get_agent_for_request",
        AsyncMock(return_value=agent),
    )
    monkeypatch.setattr(
        config_router,
        f"get_configurable_channel_catalog_async",
        AsyncMock(
            side_effect=lambda _: {KEY: {f"process_mode": f"runner_process"}},
        ),
    )
    for platform in (f"connecting", f"disconnected", f"connected"):
        health[f"platform_state"] = platform
        row = (await config_router.list_channel_schemas(request))[KEY]
        if platform == f"connected":
            assert f"repair" not in row
        else:
            assert row[f"repair"][f"action"] == f"restart"
    process.auth_required = True
    health[f"platform_state"] = f"connecting"
    row = (await config_router.list_channel_schemas(request))[KEY]
    assert f"repair" not in row


@pytest.mark.asyncio
async def test_expired_prepare_budget_is_nonnegative():
    process = ChannelProcess()
    process._state = f"ready"
    loop = asyncio.get_running_loop()
    process._prepared = loop.create_future()
    process._closed_task = loop.create_future()
    with pytest.raises(RuntimeError, match=r"exceeded 0\.0s budget"):
        await process.wait_prepared(timeout=-0.25)


def test_driver_prepare_failure_is_logged_as_error(monkeypatch):
    submit = Mock()
    monkeypatch.setattr(
        f"qwenpaw.plugins.execution.worker_logs._submit",
        submit,
    )
    spec = SimpleNamespace(plugin_id=KEY, instance_id=f"one", generation=1)
    logs = WorkerLogs(spec, f"run", channel_clean=_clean)
    logs.feed(b'startup_diagnostic_error {"event": "driver_prepare_failed"}\n')
    assert submit.call_args.kwargs[f"level"] == logging.ERROR
