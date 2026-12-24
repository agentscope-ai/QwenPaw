# -*- coding: utf-8 -*-
"""Normal generic plugin supervision through actual OS workers and IPC."""

import asyncio
import base64
import hashlib
import logging
from dataclasses import replace
from pathlib import Path
import os
import sys
import threading
import time

import pytest
import pytest_asyncio

import csv
from contextlib import contextmanager
import py_compile
import shutil
import stat
import subprocess
from types import SimpleNamespace
import zipfile

from packaging.markers import default_environment
from qwenpaw.plugins import dependency_maintenance as maintenance
from qwenpaw.plugins.dependency_context import DependencyEnvironmentContext
from qwenpaw.plugins.dependency_gate import SharedDependencyError
from qwenpaw.plugins.dependency_transaction import (
    _owned,
    publish,
    rollback,
    verify_payload,
)
from qwenpaw.plugins.dependency_upgrade import DependencyUpgradeManager
from qwenpaw.plugins.execution.dependencies import (
    DependencySnapshot,
    _installed_metadata,
    canonical_environment_path,
)
from tests.channel_support.host import (
    Host,
    _local_dependency_wheel,
    local_certifi_wheel,
    local_wheel,
)

from qwenpaw.plugins.execution import CallUnknown, PluginProcess
from tests.channel_support.process import (
    ROOT,
    alive,
    dependency_site,
    digest,
    eventually,
    launch,
    runtime_layout,
)


@pytest_asyncio.fixture
async def process():
    worker = PluginProcess()
    yield worker
    result = await worker.stop(timeout=0.5)
    assert result.exited and not result.residual


@pytest.fixture
def worker_logs(caplog, monkeypatch):
    logger = logging.getLogger("qwenpaw.plugins.worker")
    monkeypatch.setattr(logger, "propagate", False)
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.WARNING, logger=logger.name):
            yield caplog
    finally:
        logger.removeHandler(caplog.handler)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    ["relative", "absolute", "empty", "literal", "explicit"],
)
async def test_worker_ca_paths_preserve_origin_and_absolute_spelling(
    tmp_path,
    monkeypatch,
    process,
    kind,
):
    # The child starts in code_root, not this parent directory.
    monkeypatch.chdir(tmp_path)
    if kind == "absolute":
        directory = str(tmp_path / "证书 CA") + os.sep + "."
        filename = directory + os.sep + "ca.pem"
        expected_dir, expected_file = directory, filename
    elif kind == "empty":
        directory = filename = expected_dir = expected_file = ""
    else:
        directory = "~/证书 $CA %CA%" if kind == "literal" else "证书 CA"
        filename = directory + os.sep + "ca.pem"
        expected_dir = str(tmp_path / directory)
        expected_file = str(tmp_path / filename)
    monkeypatch.setenv("SSL_CERT_DIR", directory)
    monkeypatch.setenv("SSL_CERT_FILE", filename)
    private = {"SSL_CERT_DIR": "./plugin 证书"} if kind == "explicit" else {}
    if private:
        expected_dir = "./plugin 证书"
    spec, _ = launch(tmp_path, private_env=private)
    source = spec.code_root / "worker.py"
    source.write_text(
        "import os\n"
        f"assert os.environ.get('SSL_CERT_DIR') == {expected_dir!r}\n"
        f"assert os.environ.get('SSL_CERT_FILE') == {expected_file!r}\n"
        + source.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    spec = replace(spec, source_revision=digest(spec.code_root))
    assert (await process.start(spec))["state"] == "ready"
    assert await process.call("sample.echo", {"ca": "available"}) == {
        "ca": "available",
    }


@pytest.mark.asyncio
async def test_lifecycle_bidirectional_ipc_logs_and_repeated_stop(
    tmp_path,
    process,
    worker_logs,
    monkeypatch,
):
    for name in ("HOME", "QWENPAW_WORKING_DIR", "QWENPAW_RUNTIME_ID"):
        monkeypatch.setenv(name, str(tmp_path))
    spec, _ = launch(tmp_path)
    source = spec.code_root / "worker.py"
    source.write_text(
        f"import os, sys\n"
        f"assert sys.stderr.encoding.lower() == 'utf-8'\n"
        f"assert sys.__stderr__.encoding.lower() == 'utf-8'\n"
        f"assert sys.stderr.errors == 'backslashreplace'\n"
        f"sys.stderr.write('stderr 群聊事件\\n')\n"
        "assert not {'HOME', 'QWENPAW_WORKING_DIR', 'QWENPAW_RUNTIME_ID'}"
        ".intersection(os.environ)\n" + source.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    spec = replace(spec, source_revision=digest(spec.code_root))
    notices = []
    process.register_method(
        "sample.host",
        lambda params, _request: {"received": params},
    )
    process.register_notification(
        "sample.notice",
        lambda params, _request: notices.append(params),
    )
    health = await process.start(spec)
    assert health["state"] == "ready"
    probe = await process.call("sample.probe", {})
    assert (
        probe["pid"] == health["pid"] != os.getpid() and probe["isolated"] == 1
    )
    assert probe["identity"] == {
        "plugin_id": spec.plugin_id,
        "instance_id": spec.instance_id,
        "generation": 1,
    }
    assert await process.call("sample.echo", {"text": "hello"}) == {
        "text": "hello",
    }
    assert await process.call("sample.reverse", {"notice": 7}) == {
        "received": probe["identity"],
    }
    await eventually(lambda: notices == [{"notice": 7}])
    await eventually(lambda: process.health_snapshot()["log_bytes"] > 0)
    stopped = await process.stop()
    assert stopped.exited and not stopped.forced and stopped.returncode == 0
    assert not alive(probe["pid"])
    assert (await process.stop()).exited
    for marker in (
        "sample SDK connected",
        "sample SDK diagnostic",
        f"stderr 群聊事件",
    ):
        await eventually(lambda: marker in worker_logs.text)
        record = next(r for r in worker_logs.records if marker in r.message)
        assert record.name == "qwenpaw.plugins.worker"
        assert record.levelno == logging.WARNING
        for value in (
            spec.plugin_id,
            spec.instance_id,
            "generation=1",
            "mode=run",
            "stderr",
        ):
            assert value in record.getMessage()


@pytest.mark.asyncio
async def test_startup_failure_preserves_redacted_cause_after_log_flood(
    tmp_path,
    process,
    worker_logs,
    monkeypatch,
):
    from qwenpaw.plugins.execution import worker_logs as log_bridge

    monkeypatch.setattr(log_bridge, "monotonic", lambda: 1.0)
    spec, _ = launch(tmp_path)
    source = spec.code_root / "worker.py"
    source.write_text(
        "import sys\n"
        "class Worker:\n"
        "    def bind(self, context): self.context = context\n"
        "    async def start(self, config):\n"
        "        for _ in range(100): print('sdk noise', file=sys.stderr)\n"
        "        try:\n"
        "            raise ValueError(\n"
        "                'https://user:url-secret@example.test/ws?ticket=query-secret '\n"
        "                + config['app_secret'])\n"
        "        except ValueError as cause:\n"
        "            raise RuntimeError('component startup failed') from cause\n"
        "    async def stop(self): pass\n",
    )
    spec = replace(
        spec,
        source_revision=digest(spec.code_root),
        config={**spec.config, "app_secret": "unlabelled-config-secret"},
    )
    await process.start(spec)
    await eventually(
        lambda: process.health_snapshot()["component_state"] == "failed",
    )
    await eventually(lambda: "component startup failed" in worker_logs.text)
    output = worker_logs.text
    assert "ValueError" in output and "RuntimeError" in output
    assert "worker.py" in output and "component_start" in output
    assert "example.test/ws" in output
    for secret in ("url-secret", "query-secret", "unlabelled-config-secret"):
        assert secret not in output
    assert (await process.stop()).exited


def test_windows_crypto_paths_are_normalized_before_native_lookup():
    from importlib import metadata

    script = r"""
import importlib.util
import ntpath
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, sys.argv[2])
spec = importlib.util.spec_from_file_location("worker", sys.argv[1])
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
worker._install_windows_crypto_path_fix()
assert "Crypto" not in sys.modules  # Optional SDK remains lazy.
from Crypto.Util import _file_system, _raw_api
_file_system.os = SimpleNamespace(path=ntpath)
for root in ("C:\\sdk", "\\\\?\\C:\\sdk", "\\\\?\\UNC\\server\\share",
             "\\\\?\\C:\\" + "long-folder\\" * 30):
    root = root.rstrip("\\")
    _file_system.__file__ = root + "\\Crypto\\Util\\_file_system.py"
    actual = _raw_api.pycryptodome_filename(["Crypto", "Util"], "_cpuid_c.pyd")
    assert actual == root + "\\Crypto\\Util\\_cpuid_c.pyd", actual
"""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            script,
            str(ROOT / "src/qwenpaw/plugins/execution/worker.py"),
            str(metadata.distribution("pycryptodome").locate_file("")),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(f"mode", [f"cp936", f"no_reconfigure"])
def test_redirect_ordinary_output_configures_utf8_stderr(mode):
    """Ensure worker stderr uses UTF-8 even under non-UTF-8 host codepages."""
    setup = (
        f"sys.stderr = sys.__stderr__ = open("
        f"2, 'w', encoding='cp936', errors='strict', "
        f"buffering=1, closefd=False)\n"
        if mode == f"cp936"
        else f"sys.stderr = None\n"
    )
    script = (
        f"import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('boot', sys.argv[1])\n"
        f"boot = importlib.util.module_from_spec(spec)\n"
        f"spec.loader.exec_module(boot)\n"
        f"{setup}"
        f"boot._redirect_ordinary_output()\n"
        f"assert sys.stderr.encoding.lower() == 'utf-8'\n"
        f"assert sys.stderr.errors == 'backslashreplace'\n"
        f"sys.stderr.write('stderr: 目前 \\U0001f600 \\ud800\\n')\n"
        f"if sys.__stderr__ is sys.stderr:\n"
        f"    sys.__stderr__.write('orig: 群聊事件\\n')\n"
    )
    result = subprocess.run(
        [
            sys.executable,
            f"-I",
            f"-c",
            script,
            str(ROOT / f"src/qwenpaw/plugins/execution/bootstrap.py"),
        ],
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr.decode(f"utf-8", f"replace")
    decoded = result.stderr.decode(f"utf-8")
    assert f"stderr: 目前 \U0001f600 \\ud800" in decoded
    if mode == f"cp936":
        assert f"orig: 群聊事件" in decoded


@pytest.mark.skipif(os.name != "nt", reason="Windows extended-length paths")
@pytest.mark.asyncio
async def test_windows_worker_imports_crypto_from_extended_path(
    tmp_path,
    process,
    worker_logs,
):
    from importlib import metadata

    site = tmp_path / "dependencies"
    distribution = metadata.distribution("pycryptodome")
    shutil.copytree(distribution.locate_file("Crypto"), site / "Crypto")
    site = Path("\\\\?\\" + str(site.resolve()))
    spec, _ = launch(tmp_path, dependency_paths=(site,))
    source = spec.code_root / "worker.py"
    source.write_text(
        source.read_text().replace(
            "    async def start(self, config):\n",
            "    async def start(self, config):\n"
            "        from Crypto.Cipher import AES\n"
            "        key = bytes.fromhex('000102030405060708090a0b0c0d0e0f')\n"
            "        plain = bytes.fromhex('00112233445566778899aabbccddeeff')\n"
            "        assert AES.new(key, AES.MODE_ECB).encrypt(plain).hex() == "
            "'69c4e0d86a7b0430d8cdb78070b4c55a'\n",
        ),
    )
    await process.start(replace(spec, source_revision=digest(spec.code_root)))
    await eventually(
        lambda: process.health_snapshot()["component_state"]
        in {"ready", "failed"},
    )
    assert (
        process.health_snapshot()["component_state"] == "ready"
    ), worker_logs.text
    assert (await process.stop()).exited


@pytest.mark.asyncio
async def test_log_flood_is_bounded_redacted_and_keeps_ipc_responsive(
    tmp_path,
    process,
    worker_logs,
    monkeypatch,
):
    from qwenpaw.plugins.execution import worker_logs as log_bridge

    # Keep one rate window even when a CI machine reads the pipe slowly.
    monkeypatch.setattr(log_bridge, "monotonic", lambda: 1.0)
    spec, _ = launch(tmp_path)
    health = await process.start(spec)
    await eventually(lambda: "sample SDK diagnostic" in worker_logs.text)
    await eventually(
        lambda: '"phase": "component_started"' in worker_logs.text,
    )
    worker_logs.clear()
    baseline = process.health_snapshot()["log_bytes"]
    cleaned = []
    clean = log_bridge._clean

    def observe_clean(text):
        cleaned.append(text)
        return clean(text)

    monkeypatch.setattr(log_bridge, "_clean", observe_clean)
    complex_line = "a-b." * 1024
    diagnostic = (
        "credential-check \x1b[31mAuthorization: Bearer bearer-secret\x1b[0m\r\n"
        "https://api.telegram.org/bot123456:telegram-secret/sendMessage\n"
        "https://example.test/?token=query-secret&ok=yes\n"
        "Authorization: token ghp_secretvalue\n"
        "Cookie: session=first_secret; auth=second_secret\n"
    )
    diagnostic += complex_line + "\n"
    diagnostic += "a-b." * 900 + ' api_token="complex-secret"\n'
    text = diagnostic + "long-line " + "x" * (128 * 1024) + "\n"
    text += ("flood-line " + "y" * 120 + "\n") * 2048
    progress = []

    async def heartbeat():
        while True:
            progress.append(process.health_snapshot()["log_bytes"])
            await asyncio.sleep(0)

    beating = asyncio.create_task(heartbeat())
    try:
        size = await asyncio.wait_for(
            process.call("sample.logs", {"text": text}),
            3,
        )
        await eventually(
            lambda: process.health_snapshot()["log_bytes"] == baseline + size,
        )
    finally:
        beating.cancel()
        await asyncio.gather(beating, return_exceptions=True)
    assert size == len(text.encode())
    assert any(baseline < count < baseline + size for count in progress)
    assert complex_line in cleaned
    # Exhausted windows must reject before decoding/redacting more records.
    cleaned_before = len(cleaned)
    rejected = (complex_line + "\n") * 8
    size += await asyncio.wait_for(
        process.call("sample.logs", {"text": rejected}),
        3,
    )
    await eventually(
        lambda: process.health_snapshot()["log_bytes"] == baseline + size,
    )
    assert len(cleaned) == cleaned_before
    assert cleaned_before <= 31
    assert await asyncio.wait_for(
        process.call("sample.echo", {"ok": 1}),
        1,
    ) == {
        "ok": 1,
    }
    await eventually(
        lambda: process.health_snapshot()["log_bytes"] == baseline + size,
    )
    stopped = await asyncio.wait_for(process.stop(), 3)
    assert stopped.exited and not stopped.forced and stopped.returncode == 0
    assert not alive(health["pid"])
    await eventually(lambda: "omitted" in worker_logs.text.lower())
    messages = [r.getMessage() for r in worker_logs.records]
    output = "\n".join(messages)
    assert "credential-check" in output and "long-line" in output
    assert "api.telegram.org" in output and "example.test" in output
    assert "a-b." * 32 in output and "api_token=" in output
    assert "truncated" in output.lower()
    assert len(messages) <= 32
    assert sum(len(message.encode()) for message in messages) <= 64 * 1024
    assert max(len(message.encode()) for message in messages) <= 4096
    for secret in (
        "bearer-secret",
        "123456:telegram-secret",
        "query-secret",
        "ghp_secretvalue",
        "first_secret",
        "second_secret",
        "complex-secret",
    ):
        assert secret not in output
    assert "\x1b" not in output and "\r" not in output


@pytest.mark.asyncio
async def test_crash_before_asyncio_reports_exit(tmp_path, process):
    spec, _ = launch(tmp_path)
    await process.start(spec)
    child = process._process
    assert not process.exited_before_stop
    child.kill()
    # Keep the exit callback queued while observing the worker through the OS.
    deadline = time.monotonic() + 5
    while alive(child.pid):
        assert time.monotonic() < deadline
        time.sleep(0.001)
    assert child.returncode is None
    assert process.exited_before_stop
    result = await process.stop(timeout=5)
    assert result.exited and not result.residual
    assert result.acknowledged is False
    assert process.exited_before_stop


@pytest.mark.asyncio
async def test_crash_restarts_generation_and_retains_host_handler(
    tmp_path,
    process,
    worker_logs,
):
    spec, _ = launch(tmp_path, restart_limit=1, restart_backoff=0.02)
    seen = []
    process.register_method(
        "sample.host",
        lambda params, _request: seen.append(params) or params,
    )
    process.register_notification(
        "sample.notice",
        lambda _params, _request: None,
    )
    first = await process.start(spec)
    with pytest.raises(CallUnknown):
        await process.call("sample.crash", {})
    await eventually(
        lambda: process.health_snapshot()["state"] == "ready"
        and process.health_snapshot()["generation"] == 2,
    )
    fresh = await process.call("sample.probe", {})
    assert fresh["pid"] != first["pid"] and not alive(first["pid"])
    assert (await process.call("sample.reverse", {}))["generation"] == 2
    assert seen == [fresh["identity"]]
    for generation in (1, 2):
        await eventually(
            lambda: any(
                "sample SDK diagnostic" in r.getMessage()
                and f"generation={generation}" in r.getMessage()
                and spec.instance_id in r.getMessage()
                for r in worker_logs.records
            ),
        )


@pytest.mark.asyncio
async def test_blocked_sdk_start_keeps_parent_loop_responsive(
    tmp_path,
    process,
    worker_logs,
):
    spec, marker = launch(tmp_path, mode="blocked")
    ticks = []

    async def heartbeat():
        while not marker.exists():
            ticks.append(1)
            await asyncio.sleep(0.01)

    beating = asyncio.create_task(heartbeat())
    health = await process.start(spec)
    await eventually(marker.exists)
    await beating
    # A parent request/task can run while the child SDK blocks its own loop.
    assert (
        ticks
        and await asyncio.wait_for(asyncio.sleep(0, result="responsive"), 0.1)
        == "responsive"
    )
    assert int(marker.read_text()) == health["pid"]
    await eventually(lambda: '"event": "startup_slow"' in worker_logs.text)
    assert (
        sum('"await_frames"' in row.message for row in worker_logs.records)
        == 1
    )
    stopped = await asyncio.wait_for(process.stop(timeout=0.3), 3)
    assert stopped.exited and stopped.forced and not alive(health["pid"])


@pytest.mark.parametrize("readonly", [False, True])
def test_source_backup_and_restore_preserve_contents_and_mode(
    tmp_path,
    readonly,
):
    from qwenpaw.plugins.dependency_transaction import (
        backup_source,
        restore_source,
    )

    target = tmp_path / "installed"
    target.mkdir()
    source = target / "plugin.py"
    content = b"VALUE = 'original'\n"
    source.write_bytes(content)
    source.chmod(stat.S_IREAD if readonly else 0o755)
    mode = stat.S_IMODE(source.stat().st_mode)
    operation = tmp_path / "operation"
    operation.mkdir()
    before = backup_source(operation, target)
    assert source.read_bytes() == content
    assert stat.S_IMODE(source.stat().st_mode) == mode
    source.chmod(mode | stat.S_IWRITE)
    source.write_bytes(b"VALUE = 'changed'\n")
    restore_source(operation, {"source_before": before})
    assert source.read_bytes() == content
    assert stat.S_IMODE(source.stat().st_mode) == mode


@pytest.mark.asyncio
async def test_forced_stop_reaps_uncooperative_process_tree(tmp_path, process):
    spec, marker = launch(tmp_path, mode="tree", restart_limit=2)
    health = await process.start(spec)
    await eventually(marker.exists)
    descendant = int(marker.read_text())
    assert alive(descendant) and alive(health["pid"])
    result = await process.stop(timeout=0.3)
    assert result.exited and result.forced and result.residual == ()
    assert not alive(descendant) and not alive(health["pid"])
    assert process.health_snapshot()["state"] == "stopped"


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.name != "nt",
    reason="Windows Job and venv host ownership",
)
async def test_host_exit_reaps_uncooperative_process_tree(tmp_path):
    import json
    import sysconfig
    import venv
    from contextlib import suppress

    import psutil

    from .timing import WAIT_TIMEOUT

    runtime = tmp_path / "runtime"
    venv.EnvBuilder(with_pip=False, symlinks=False).create(runtime)
    site = Path(
        sysconfig.get_path(
            "purelib",
            vars={"base": str(runtime), "platbase": str(runtime)},
        ),
    )
    (site / "test-runtime.pth").write_text(
        sysconfig.get_path("purelib") + "\n",
    )
    executable = runtime / "Scripts/python.exe"
    script = """
import asyncio, json, os, sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], str(Path(sys.argv[1]) / 'src')]
from qwenpaw.plugins.execution import PluginProcess
from tests.channel_support.process import launch, eventually

async def main():
    process = PluginProcess()
    spec, marker = launch(
        Path(sys.argv[2]), mode='tree', restart_limit=2,
        python_executable=Path(sys.argv[3]),
    )
    await process.start(spec)
    await eventually(marker.exists)
    probe = await process.call('sample.probe', {})
    data = json.dumps([os.getpid(), probe['pid'], int(marker.read_text())])
    sys.stdout.buffer.write(data.encode() + b'\\n')
    sys.stdout.buffer.flush()
    await asyncio.Event().wait()

asyncio.run(main())
"""
    host = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        str(ROOT),
        str(tmp_path),
        str(executable),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    members = []
    owner = psutil.Process(host.pid)
    try:
        line = await asyncio.wait_for(host.stdout.readline(), WAIT_TIMEOUT)
        assert line, await host.stderr.read()
        host_pid, worker_pid, descendant = json.loads(line)
        owner = psutil.Process(host_pid)
        members = owner.children(recursive=True)
        assert {worker_pid, descendant} <= {member.pid for member in members}
        assert len({host_pid, worker_pid, descendant}) == 3
        assert all(alive(member.pid) for member in members)
        owner.kill()
        await asyncio.wait_for(host.wait(), WAIT_TIMEOUT)
        await eventually(lambda: all(not alive(p.pid) for p in members))
    finally:
        with suppress(psutil.NoSuchProcess, PermissionError):
            members.extend(psutil.Process(host.pid).children(recursive=True))
        with suppress(psutil.NoSuchProcess):
            owner.kill()
        for member in members:
            with suppress(psutil.NoSuchProcess):
                member.kill()
        with suppress(ProcessLookupError):
            if host.returncode is None:
                host.kill()
        await asyncio.wait_for(host.communicate(), WAIT_TIMEOUT)


@pytest.mark.asyncio
async def test_cancel_inflight_call_cleans_up_and_next_request_succeeds(
    tmp_path,
    process,
):
    spec, marker = launch(tmp_path)
    await process.start(spec)
    pending = asyncio.create_task(process.call("sample.slow", {}))
    await eventually(Path(str(marker) + ".pending").exists)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert await process.call("sample.echo", {"after": "cancel"}) == {
        "after": "cancel",
    }
    unknown = process.health_snapshot()["unknown_outcomes"]
    assert len(unknown) == 1 and unknown[0]["method"] == "sample.slow"
    assert unknown[0]["reason_code"] == "PLATFORM_RESULT_UNKNOWN"


@pytest.mark.asyncio
async def test_large_text_and_attachment_payload_roundtrip_is_exact(
    tmp_path,
    process,
):
    spec, _ = launch(tmp_path)
    await process.start(spec)
    binary = bytes(range(256)) * 3300
    value = {
        "text": "  原文\n⟦ unchanged ⟧  ",
        "attachments": [
            "data:application/octet-stream;base64,"
            + base64.b64encode(binary).decode(),
        ],
    }
    assert len(value["attachments"][0]) > 1024 * 1024
    received = await process.call("sample.echo", value)
    assert received == value
    assert (
        base64.b64decode(received["attachments"][0].split(",", 1)[1]) == binary
    )


@pytest.mark.asyncio
async def test_cancelled_payload_write_retains_cleanup_until_retry(
    monkeypatch,
):
    from qwenpaw.plugins.execution.payloads import PayloadStore

    store = await PayloadStore.acreate()
    process = PluginProcess()
    process._payloads = store
    assert process._process is None and process._spawn_task is None
    loop = asyncio.get_running_loop()
    entered, release = threading.Event(), threading.Event()
    original_open = store._open
    opened = []

    def blocked_open(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        fd = original_open(*args, **kwargs)
        opened.append(fd)
        return fd

    monkeypatch.setattr(store, "_open", blocked_open)
    pending = asyncio.create_task(
        store.stage(
            '"' + "x" * (1024 * 1024) + '"',
            max_frame_bytes=64,
            deadline=loop.time() + 5,
        ),
    )
    try:
        await eventually(entered.is_set)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        stopped = await process.stop(timeout=0.02)
        assert not stopped.exited
        stopped = await asyncio.shield(process._cleanup_task)
        assert stopped.residual == ("PAYLOAD_STORE_REMAINING",)
        assert process._payloads is store
        assert store.root.is_dir()
        assert store.pending_snapshot()["pending_files"] == 1
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        try:
            stopped = await process.stop(timeout=3)
            assert stopped.exited and not stopped.residual
            assert process._payloads is None
            assert not store.root.exists()
            repeated = await process.stop(timeout=0.1)
            assert repeated.exited and not repeated.residual
        finally:
            assert await store.cleanup(deadline=loop.time() + 3)
    assert opened  # The late write still had a valid directory handle.
    assert not store.root.exists()
    assert store.pending_snapshot()["pending_files"] == 0


@pytest.mark.asyncio
async def test_payload_quota_waits_for_confirmed_discard(monkeypatch):
    from qwenpaw.plugins.execution.errors import FrameLimitError
    from qwenpaw.plugins.execution.payloads import PayloadLimits, PayloadStore

    message = '"' + "原" * (400 * 1024) + '"'
    size = len(message.encode("utf-8"))
    store = await PayloadStore.acreate(
        PayloadLimits(max_pending_files=1, max_pending_bytes=size),
    )
    loop = asyncio.get_running_loop()
    entered, release = threading.Event(), threading.Event()
    original_unlink = store._unlink

    async def stage():
        return await store.stage(
            message,
            max_frame_bytes=64,
            deadline=loop.time() + 5,
        )

    try:
        results = await asyncio.gather(
            stage(),
            stage(),
            return_exceptions=True,
        )
        assert sum(isinstance(row, FrameLimitError) for row in results) == 1
        reference, token = next(
            row for row in results if isinstance(row, tuple)
        )
        assert len(reference.encode("utf-8")) < 1024

        def blocked_unlink(direction, name):
            if name == token + ".json":
                entered.set()
                assert release.wait(3)
            return original_unlink(direction, name)

        monkeypatch.setattr(store, "_unlink", blocked_unlink)
        store.discard(token)
        await eventually(entered.is_set)
        snapshot = store.pending_snapshot()
        assert snapshot["pending_files"] == 1
        assert snapshot["pending_bytes"] == size
        with pytest.raises(FrameLimitError):
            await stage()
        release.set()
        await store.adiscard(token)
        assert store.pending_snapshot()["pending_bytes"] == 0
        _, replacement = await stage()
        await store.adiscard(replacement)
    finally:
        release.set()
        assert await store.cleanup(deadline=loop.time() + 3)
    assert not store.root.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("layout", "supplied_snapshot"),
    [("source", False), ("frozen", False), ("frozen", True)],
)
async def test_runtime_roots_interpreter_and_dependency_visible_in_worker(
    tmp_path,
    monkeypatch,
    process,
    layout,
    supplied_snapshot,
):
    from qwenpaw.plugins.channel_bootstrap import (
        resolve_default_channel_runtime,
    )

    monkeypatch.setattr(
        "qwenpaw.config.utils.get_config_path",
        lambda: tmp_path / "config.json",
    )
    if layout == "frozen":
        expected_support, site = runtime_layout(tmp_path, monkeypatch)
        # Desktop staging shares support and configured dependency roots;
        # the interpreter also contributes its own native site-packages.
        import json

        manifest = Path(os.environ["QWENPAW_CHANNEL_RUNTIME_MANIFEST"])
        data = json.loads(manifest.read_text())
        data["dependency_paths"] = ["support"]
        manifest.write_text(json.dumps(data))
        monkeypatch.setenv(
            "QWENPAW_CHANNEL_DEPENDENCY_PATHS",
            json.dumps([str(expected_support)]),
        )
        runtime = resolve_default_channel_runtime()
        shutil.copytree(
            site,
            runtime.dependency_install_target,
            dirs_exist_ok=True,
        )
        site = runtime.dependency_install_target
    else:
        site = dependency_site(tmp_path / "dependencies")
        runtime = resolve_default_channel_runtime()
        expected_support = ROOT / "src"
        runtime = replace(runtime, dependency_paths=(site,))
    assert runtime.support_root == expected_support
    assert site in runtime.dependency_paths
    spec, _ = launch(
        tmp_path,
        python_executable=runtime.python_executable,
        support_root=runtime.support_root,
        dependency_paths=runtime.dependency_paths,
    )
    requirements = spec.code_root / "requirements.txt"
    requirements.write_text("sample-shared-sdk==1.0\n")
    spec = replace(
        spec,
        config={**spec.config, "sdk": True},
        requirements_path=requirements,
        source_revision=digest(spec.code_root),
    )
    from qwenpaw.envs import store
    from qwenpaw.plugins import dependency_maintenance as maintenance

    selected_root = maintenance.state_root()
    if layout == "source":
        scope = "a" * 64
        monkeypatch.setattr(maintenance, "_READER_SCOPE", scope)
        monkeypatch.setenv("QWENPAW_DEPENDENCY_READER_SCOPE", "b" * 64)
        maintenance.prepare_reader_scope(
            (*runtime.dependency_paths, *maintenance.host_sites()),
            scope,
        )
    key = "QWENPAW_DEPENDENCY_STATE_DIR"
    store._apply_to_environ({key: str(tmp_path / "untrusted-state")})
    assert maintenance.state_root() == selected_root
    monkeypatch.setenv(key, str(tmp_path / "direct-mutation"))
    from qwenpaw.plugins.dependency_gate import admit_shared_dependencies
    from qwenpaw.plugins.dependency_usage import (
        DependencyDeclaration,
        DependencyUsageRegistry,
    )
    from qwenpaw.plugins.install_lock import environment_observation
    from qwenpaw.plugins.ownership import RuntimeOwners

    async def audit():
        async with environment_observation(runtime.dependency_paths):
            return (await process.audit(spec)).snapshot

    usage = DependencyUsageRegistry(RuntimeOwners())
    token = usage.declare(
        DependencyDeclaration(
            spec.plugin_id,
            spec.source_revision,
            ("sample-shared-sdk==1.0",),
            None,
        ),
    )
    snapshot = await audit() if supplied_snapshot else None
    admitted = await admit_shared_dependencies(
        audit,
        plugin_id=spec.plugin_id,
        requirements_file=requirements,
        usage_registry=usage,
        admission_token=token,
        targets=runtime.dependency_paths,
        snapshot=snapshot,
        validate=lambda: None,
    )
    assert str(canonical_environment_path(site)) in admitted.dependency_sites
    if layout == "frozen":
        assert expected_support in runtime.dependency_paths
        assert (
            str(canonical_environment_path(expected_support))
            not in admitted.dependency_sites
        )
        native = Path(admitted.prefix) / (
            "Lib/site-packages"
            if os.name == "nt"
            else (
                f"lib/python{sys.version_info.major}.{sys.version_info.minor}/"
                "site-packages"
            )
        )
        assert (
            str(canonical_environment_path(native))
            in admitted.dependency_sites
        )
    await process.start(spec)
    probe = await process.call("sample.probe", {})
    assert Path(probe["dependency_state"]) == selected_root
    if layout == "source":
        directory = maintenance._readers_dir(site) / scope
        assert list(directory.glob(f"{probe['pid']}-*.lease"))
        assert not list(maintenance._readers_dir(site).glob("*.lease"))
    assert any(
        row["pid"] == probe["pid"] for row in maintenance.live_readers([site])
    )
    with pytest.raises(RuntimeError, match="BUSY"):
        with maintenance.maintenance([site], "test", "token"):
            pytest.fail("active worker allowed maintenance")
    assert probe["sdk"] == "offline-sdk" and probe["isolated"] == 1
    assert (
        Path(probe["executable"]).resolve()
        == Path(runtime.python_executable).resolve()
    )
    assert Path(probe["source"]).parent == spec.code_root
    assert "sample_shared_sdk" not in sys.modules


@pytest.mark.parametrize(
    ("layout", "allowed"),
    [
        ("conda-overlay", True),
        ("conda-native", False),
        ("venv-native", True),
        ("system", False),
        ("conda-overlap", False),
        ("conda-symlink", False),
        ("conda-native-alias", False),
        ("immutable-alias", False),
        ("explicit-target", True),
        ("sibling-target", False),
        ("bundle", False),
        ("bundle-alias", False),
        ("sibling-target-alias", False),
    ],
)
def test_dependency_site_permission_follows_real_target(
    tmp_path,
    layout,
    allowed,
):
    from qwenpaw.plugins.dependency_transaction import (
        dependency_site_is_mutable,
    )

    prefix, managed = tmp_path / "python", tmp_path / "plugin_runtime"
    native, overlay = prefix / "lib/site-packages", managed / "site"
    native.mkdir(parents=True)
    overlay.mkdir(parents=True)
    if layout.startswith("conda"):
        (prefix / "conda-meta").mkdir()
    elif layout == "venv-native":
        (prefix / "pyvenv.cfg").write_text("home = /synthetic\n")
    site = (
        overlay if layout in {"conda-overlay", "immutable-alias"} else native
    )
    if layout.startswith(("explicit-target", "sibling-target", "bundle")):
        site = tmp_path / "host-selected/site"
        site.mkdir(parents=True)
    if layout == "conda-overlap":
        managed = prefix
    elif layout == "conda-symlink":
        site = managed / "linked"
        site.symlink_to(native, target_is_directory=True)
    target = site.parent / "other" if layout.startswith("sibling") else site
    immutable = (site,) if layout.startswith(("immutable", "bundle")) else ()
    if layout.endswith("-alias"):
        root = prefix if layout.startswith("conda") else site.parent
        alias = root.with_name(root.name.upper())
        if not alias.exists() or not alias.samefile(root):
            pytest.skip("filesystem has no case aliases")
        if layout.startswith("conda"):
            prefix = alias
        else:
            target = alias / target.name
            immutable = (alias,) if immutable else ()
    context = DependencyEnvironmentContext(
        str(prefix / "bin/python"),
        ROOT / "src",
        (site,),
        target,
        immutable,
    ).to_mapping()
    assert (
        dependency_site_is_mutable(site, prefix, managed, context) is allowed
    )


@pytest.fixture
def dependency_files(tmp_path):
    """Small installed tree shared by preparation and transaction checks."""

    prefix, site = tmp_path / "python", tmp_path / "plugin_runtime/site"
    prefix.mkdir()
    (prefix / "pyvenv.cfg").write_text("home = /synthetic\n")
    site.mkdir(parents=True)
    module = site / "sample_shared_sdk.py"
    module.write_bytes(b"VALUE = '0.5'\n")
    module.chmod(0o640)
    for name, version in (
        ("sample_shared_sdk", "0.5"),
        ("certifi", "2026.10.19"),
    ):
        metadata = site / f"{name}-{version}.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        )
        paths = [f"{metadata.name}/METADATA", f"{metadata.name}/RECORD"]
        if name == "sample_shared_sdk":
            paths.append(module.name)
        (metadata / "RECORD").write_text(
            "".join(f"{path},,\n" for path in paths),
        )
    (site / "neighbor.txt").write_bytes(b"unowned\x00")
    (site / "neighbor.txt").chmod(0o604)
    directory = tmp_path / "operations/reviewed"
    directory.mkdir(parents=True)
    wheel = _local_dependency_wheel(
        tmp_path / "new",
        "sample-shared-sdk",
        "1.0",
        {"sample_shared_sdk.py": b"VALUE = '1.0'\n"},
    )
    return SimpleNamespace(
        prefix=prefix,
        site=site,
        module=module,
        directory=directory,
        wheel=wheel,
    )


def _dependency_snapshot(files):
    site = str(maintenance.canonical(files.site))
    rows, invalid, _ = _installed_metadata((site,))
    assert not invalid
    snapshot = DependencySnapshot(
        str(files.prefix / "bin/python"),
        str(files.prefix),
        (site,),
        default_environment(),
        ("py3-none-any",),
        rows,
        (site,),
    )
    # Exercise the worker's wire contract, including native path identity.
    return DependencySnapshot.from_mapping(snapshot.to_mapping())


def _inventory(root):
    return {
        path.relative_to(root).as_posix(): (
            path.read_bytes() if path.is_file() else None,
            stat.S_IMODE(path.stat().st_mode),
        )
        for path in root.rglob("*")
    }


@pytest.mark.parametrize("placement", ["batch", "target", "sibling"])
@pytest.mark.parametrize(
    "conflict",
    [None, "file", "module", "package", "nested_package"],
)
def test_namespace_additions_preserve_file_ownership(
    tmp_path,
    placement,
    conflict,
):
    import hashlib

    from qwenpaw.plugins.dependency_transaction import prepare_payload
    from qwenpaw.plugins.dependency_gate import _write_additions
    from qwenpaw.plugins.execution.errors import ProtocolValidationError
    from qwenpaw.plugins.wheel_additions import (
        WheelAddition,
        validate_additions,
    )

    site = tmp_path / "plugin_runtime/site"
    site.mkdir(parents=True)
    first = _local_dependency_wheel(
        tmp_path / "wheels",
        "namespace-one",
        "1.0",
        {
            (
                "sample_namespace/nested/one.py"
                if conflict == "nested_package"
                else "sample_namespace/one.py"
            ): b"VALUE = 1\n",
        },
    )
    second_path = {
        None: "sample_namespace/two.py",
        "file": "sample_namespace/one.py",
        "module": "sample_namespace.py",
        "package": "sample_namespace/__init__.py",
        "nested_package": "sample_namespace/nested/__init__.py",
    }[conflict]
    second = _local_dependency_wheel(
        first.parent,
        "namespace-two",
        "1.0",
        {second_path: b"VALUE = 2\n"},
    )
    wheels = [first, second]
    installed = placement != "batch"
    old_site = tmp_path / "sibling" if placement == "sibling" else site
    if installed:
        with zipfile.ZipFile(first) as archive:
            archive.extractall(old_site)
        wheels.remove(first)
    sites = tuple(dict.fromkeys(map(str, (site, old_site))))
    snapshot = DependencySnapshot(
        sys.executable,
        sys.prefix,
        sites,
        default_environment(),
        ("py3-none-any",),
        _installed_metadata((old_site,))[0] if installed else {},
    )
    additions = tuple(
        WheelAddition(path, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in wheels
    )
    before = {root: _inventory(Path(root)) for root in sites}
    if conflict:
        with pytest.raises(
            ProtocolValidationError,
            match=(
                "^DEPENDENCY_RESTART_REQUIRED$"
                if installed
                else "^DEPENDENCY_PLAN_UNVERIFIED$"
            ),
        ):
            validate_additions(additions, snapshot, site)
        if installed:
            # Upgrade planning omits mutable sites; payload custody must still
            # protect every unchanged namespace owner at publication time.
            files, _ = validate_additions(
                additions,
                replace(snapshot, sites=()),
                site,
            )
            operation = tmp_path / "operations/current"
            operation.mkdir(parents=True)
            with pytest.raises(
                RuntimeError,
                match="DEPENDENCY_PLAN_UNVERIFIED",
            ):
                prepare_payload(
                    operation,
                    snapshot.to_mapping(),
                    (),
                    {"namespace-two": site},
                    files,
                    [{"path": str(second)}],
                )
    else:
        files, proposed = validate_additions(additions, snapshot, site)
        operation = tmp_path / "operations/current"
        operation.mkdir(parents=True)
        payload = prepare_payload(
            operation,
            snapshot.to_mapping(),
            (),
            {name: site for name in proposed.distributions},
            files,
            [{"path": str(wheel)} for wheel in wheels],
        )
        assert set(payload["new"]) == {
            str(maintenance.canonical(site / path)) for path in files
        }
        for path, row in payload["new"].items():
            assert (operation / row["payload"]).read_bytes() == files[
                Path(path).relative_to(site).as_posix()
            ]
        publication = tmp_path / "publication"
        real = publication / "real"
        real.mkdir(parents=True)
        (publication / "sample_namespace").symlink_to(
            real,
            target_is_directory=True,
        )
        with pytest.raises(RuntimeError, match="DEPENDENCY_REPAIR_REQUIRED"):
            _write_additions(publication, {second_path: files[second_path]})
        assert not list(real.iterdir())
    assert {root: _inventory(Path(root)) for root in sites} == before


def _prepare_dependency_operation(
    files,
    context=None,
    *,
    extra_wheels=(),
    requirements="sample-shared-sdk==1.0\n",
):
    """Prepare the same reviewed payload for the separate publish checks."""

    snapshot = _dependency_snapshot(files)
    context = context or DependencyEnvironmentContext(
        snapshot.executable,
        ROOT / "src",
        (files.site,),
        files.site,
        (),
    )
    requirements_path = files.directory.parent / "requirements.txt"
    requirements_path.write_text(requirements)
    args = files.directory, snapshot, requirements.splitlines()
    DependencyUpgradeManager._prepare_resolution(
        *args,
        requirements_path,
        context,
    )
    shutil.copy2(files.wheel, files.directory / "wheels" / files.wheel.name)
    for wheel in extra_wheels:
        shutil.copy2(wheel, files.directory / "wheels" / wheel.name)
    _, changes, proposed, payload = DependencyUpgradeManager._prepare_payload(
        *args,
        files.site,
        context,
    )
    return {
        "id": files.directory.name,
        "environment": snapshot.to_mapping(),
        "dependency_context": context.to_mapping(),
        "changes": changes,
        "proposed": proposed,
        "payload": payload,
    }


def test_installed_worker_preserves_dependency_search_path(tmp_path):
    import json
    import venv
    from qwenpaw.plugins import dependency_worker

    runtime = tmp_path / "runtime"
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(runtime)
    python = runtime / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    library, search_path = json.loads(
        subprocess.check_output(
            [
                str(python),
                "-I",
                "-B",
                "-c",
                "import json, sys, sysconfig; "
                "print(json.dumps([sysconfig.get_path('purelib'), sys.path]))",
            ],
            text=True,
            timeout=10,
        ),
    )
    package = Path(library) / "qwenpaw" / "plugins"
    package.mkdir(parents=True)
    (package / "dependency_upgrade.py").write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "async def continue_operation(directory, preflight):\n"
        "    assert preflight\n"
        "    Path(directory, 'paths.json').write_text(json.dumps(sys.path))\n",
    )
    dependency_worker._continue(
        tmp_path,
        {"continuation_python": str(python), "support_root": library},
        preflight=True,
    )
    assert json.loads((tmp_path / "paths.json").read_text()) == search_path


@pytest.mark.parametrize("fail_phase", ["", "1", "0"])
def test_offline_upgrade_preflight_observes_site_under_maintenance(
    dependency_files,
    monkeypatch,
    tmp_path,
    fail_phase,
):
    import json

    from qwenpaw.plugins.dependency_transaction import (
        _PLAN_FIELDS,
        atomic_json,
        authenticate_plan,
    )
    from qwenpaw.plugins.dependency_upgrade import retain_maintenance_assets
    from .timing import WAIT_TIMEOUT

    monkeypatch.setenv(
        "QWENPAW_DEPENDENCY_STATE_DIR",
        str(tmp_path / "dependency-state"),
    )
    monkeypatch.setattr(maintenance, "_STATE_ROOT", None)
    files = dependency_files
    before = digest(files.site)
    operation = {
        **dict.fromkeys(_PLAN_FIELDS),
        **_prepare_dependency_operation(files),
        "approved": True,
        "status": "waiting_restart",
        "plugin_id": "offline-upgrade",
        "plugin_dirs": [str(tmp_path / "plugins")],
        "capability": "offline-test",
        "requires_restart": True,
    }
    retain_maintenance_assets(files.directory, operation, None)
    continuation = """
import asyncio
import json
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from qwenpaw.plugins import dependency_maintenance as maintenance
from qwenpaw.plugins.install_lock import environment_observation

site, directory = map(Path, sys.argv[2:4])
fail_phase, phase = sys.argv[4:]
assert maintenance.authorized(site)
capability = os.environ.pop("QWENPAW_DEPENDENCY_MAINTENANCE")
try:
    maintenance.check_admission(site)
except RuntimeError as exc:
    assert str(exc).startswith("DEPENDENCY_MAINTENANCE_REQUIRED")
else:
    raise AssertionError("Maintenance admitted an unauthorized reader.")
finally:
    os.environ["QWENPAW_DEPENDENCY_MAINTENANCE"] = capability

async def observe():
    async with environment_observation((site,), timeout=0):
        version = "0.5" if phase == "1" else "1.0"
        assert (site / "sample_shared_sdk.py").read_text().strip() == (
            f"VALUE = {version!r}"
        )
        print(f"Observed dependency {version}", flush=True)

asyncio.run(observe())
if phase == fail_phase:
    raise SystemExit(1)
if phase == "0":
    (directory / "continuation.json").write_text(json.dumps({"loaded": True}))
"""
    operation["continuation_command"] = [
        sys.executable,
        "-I",
        "-B",
        "-c",
        continuation,
        str(ROOT / "src"),
        str(files.site),
        str(files.directory),
        fail_phase,
    ]
    authenticate_plan(files.directory, operation, seal=True)
    operation_path = files.directory / "operation.json"
    atomic_json(operation_path, operation)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-S",
            str(files.directory / "worker/dependency_worker.py"),
        ],
        capture_output=True,
        text=True,
        timeout=WAIT_TIMEOUT,
        check=False,
    )
    assert "Observed dependency 0.5" in result.stdout, result.stderr
    assert ("Observed dependency 1.0" in result.stdout) == (fail_phase != "1")
    status = json.loads(operation_path.read_text())
    journal = files.directory / "journal.json"
    assert not maintenance.marker(files.site).exists()
    assert not maintenance.repair_marker(files.site).exists()
    if not fail_phase:
        assert result.returncode == 0, result.stderr
        assert status["status"] == "succeeded"
        assert files.module.read_text() == "VALUE = '1.0'\n"
        assert json.loads(journal.read_text())["phase"] == "committed"
    else:
        assert result.returncode == 1, result.stderr
        assert status["status"] == "failed"
        assert digest(files.site) == before
        if fail_phase == "1":
            assert status["error"]["code"] == "DEPENDENCY_VERIFICATION_FAILED"
            assert not journal.exists()
        else:
            assert status["error"]["code"] == "DEPENDENCY_CONTINUATION_FAILED"
            assert json.loads(journal.read_text())["phase"] == "rolled_back"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    ["paired-sdk", "helper-only", "new-edge", "host-cap", "retained-parent"],
)
async def test_shared_upgrade_resolves_paired_dependencies(
    tmp_path,
    monkeypatch,
    scenario,
):
    import hashlib
    import json

    host = await Host.create(tmp_path, monkeypatch)
    wheels = tmp_path / "wheels"
    wheels.mkdir()

    def wheel(name, version, requires=()):
        module = name.replace("-", "_")
        info = f"{module}-{version}.dist-info"
        files = {
            f"{module}.py": f"VALUE = {version!r}\n".encode(),
            f"{info}/METADATA": (
                f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
                + "".join(f"Requires-Dist: {value}\n" for value in requires)
            ).encode(),
            f"{info}/WHEEL": (
                b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\n"
                b"Tag: py3-none-any\n"
            ),
        }
        files[f"{info}/RECORD"] = (
            "".join(
                f"{path},sha256="
                f"{base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('=')},"
                f"{len(data)}\n"
                for path, data in files.items()
            )
            + f"{info}/RECORD,,\n"
        ).encode()
        path = wheels / f"{module}-{version}-py3-none-any.whl"
        with zipfile.ZipFile(path, "w") as archive:
            for filename, content in files.items():
                archive.writestr(filename, content)
        return path

    try:
        for version, requires in (
            ("1.0", ("paired-helper<2",)),
            ("2.0", ("paired-helper>=2",)),
        ):
            sdk = wheel("sample-shared-sdk", version, requires)
            helper = wheel("paired-helper", version)
            if version == "1.0":
                for path in (sdk, helper):
                    with zipfile.ZipFile(path) as archive:
                        archive.extractall(host.site)
        certifi = local_certifi_wheel(wheels)
        with zipfile.ZipFile(certifi) as archive:
            archive.extractall(host.site)
        root = (
            "sample-shared-sdk==1"
            if scenario == "retained-parent"
            else "sample-shared-sdk>=1"
        )
        core = wheel(
            "qwenpaw",
            "1.0",
            (root, "unrelated-host-missing>=1")
            + (("paired-helper<2",) if scenario == "host-cap" else ()),
        )
        with zipfile.ZipFile(core) as archive:
            archive.extractall(host.site)
        source = host.artifact(sdk=True)
        goal = (
            "paired-helper>=2"
            if scenario in {"helper-only", "retained-parent"}
            else "sample-shared-sdk>=2"
        )
        if scenario == "new-edge":
            old_tool = wheel("paired-tool", "1.0")
            wheel("paired-tool", "2.0", ("paired-helper>=2",))
            with zipfile.ZipFile(old_tool) as archive:
                archive.extractall(host.site)
            goal = "paired-tool>=2"
        public_entry = scenario == "helper-only"
        if public_entry:
            manifest = json.loads((source / "plugin.json").read_text())
            manifest["entry"]["backend"] = "main.py"
            manifest["dependencies"] = [goal]
            (source / "main.py").write_text("")
            (source / "plugin.json").write_text(json.dumps(manifest))
        requirements_file = source / "requirements.txt"
        if scenario == "new-edge":
            manifest_path = source / "plugin.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["sdk"] = {
                "version": "1.2.0",
                "capabilities": ["dependencies"],
            }
            manifest["optional_dependencies"] = {"transport": [goal]}
            manifest_path.write_text(json.dumps(manifest))
            descriptor_path = source / "channel.json"
            descriptor = json.loads(descriptor_path.read_text())
            descriptor.pop("requirements_file")
            descriptor.update(schema_version=3, requires=["transport"])
            descriptor_path.write_text(json.dumps(descriptor))
            requirements_file.unlink()
        else:
            requirements_file.write_text(
                ("sample-shared-sdk>=1" if public_entry else goal) + "\n",
            )

        # Bound the observed metadata to the fixture's actual installed tree.
        async def audit(_description):
            rows, invalid, _ = _installed_metadata((str(host.site),))
            assert not invalid
            return DependencySnapshot(
                sys.executable,
                sys.prefix,
                (str(host.site),),
                default_environment(),
                ("py3-none-any",),
                rows,
                (str(host.site),),
            )

        monkeypatch.setattr(
            host.loader._channel_backend,
            "audit_dependencies",
            audit,
        )
        if public_entry:
            monkeypatch.setattr(
                host.loader._python_backend,
                "audit_dependencies",
                audit,
            )
            monkeypatch.setattr(
                host.loader._python_backend,
                "dependency_environment",
                lambda _description, _snapshot: (
                    DependencyEnvironmentContext.from_runtime(
                        host.registry.channel_runtime,
                    )
                ),
            )
        calls = []

        def offline(command, **kwargs):
            goals = Path(command[command.index("-r") + 1]).read_text()
            assert "unrelated-host-missing" not in goals
            assert "qwenpaw" not in goals
            calls.append(goals)
            return subprocess.run(
                [*command, "--no-index", "--find-links", str(wheels)],
                capture_output=True,
                text=True,
                check=False,
                timeout=kwargs["timeout"],
            )

        monkeypatch.setattr(
            host.loader,
            "_run_subprocess_with_streaming_log",
            offline,
        )
        before = _inventory(host.site)
        manager = DependencyUpgradeManager(host.loader)
        if scenario in {"host-cap", "retained-parent"}:
            with pytest.raises(SharedDependencyError) as refused:
                await manager.stage(source)
            assert refused.value.reason_code == "DEPENDENCY_CONFLICT"
            installed = (await audit(None)).distributions
            proposed = {
                **installed,
                "paired-helper": {
                    **installed["paired-helper"],
                    "version": "2.0",
                },
            }
            if scenario == "host-cap":
                proposed["sample-shared-sdk"] = {
                    **installed["sample-shared-sdk"],
                    "version": "2.0",
                    "requires_dist": ("paired-helper>=2",),
                }
            with pytest.raises(SharedDependencyError) as refused:
                manager._check_core(
                    proposed,
                    default_environment(),
                    installed,
                    [{"name": "paired-helper"}],
                )
            assert refused.value.reason_code == "DEPENDENCY_CONFLICT"
        else:
            if scenario == "paired-sdk":
                from qwenpaw.plugins.dependency_upgrade import (
                    DependencyUpgradeRequired,
                )

                with pytest.raises(DependencyUpgradeRequired) as upgrade:
                    await host.loader._acquire_dependency_wheels(
                        SimpleNamespace(),
                        SimpleNamespace(
                            python_executable=sys.executable,
                            code_root=source,
                        ),
                        await audit(None),
                        host.site,
                        "feishu",
                        source / "requirements.txt",
                    )
                result = upgrade.value.operation
                assert (
                    len(calls) == 2
                )  # One preference failure + one hard-only solve; stage reuses wheels.
            else:
                result = await manager.stage(
                    source,
                    entry="backend" if public_entry else None,
                )
            assert result["status"] == "needs_confirmation"
            operation = manager._read(result["id"])
            if public_entry:
                assert operation["dependency_entry"] == "backend"
                assert goal in calls[-1]
            for name in ("sample-shared-sdk", "paired-helper"):
                assert operation["proposed"][name]["version"] == "2.0"
            assert {row["name"] for row in result["changes"]} == {
                "sample-shared-sdk",
                "paired-helper",
                *({"paired-tool"} if scenario == "new-edge" else ()),
            }
            assert "sample-shared-sdk>=1" in calls[-1]
            if scenario == "new-edge":
                assert goal in calls[0]
                assert "sample-shared-sdk>=1" not in calls[0]
        assert _inventory(host.site) == before
    finally:
        await host.close()


@pytest.mark.parametrize(
    "layout",
    [
        "sibling-target",
        "conda-native",
        "system",
        "bundle",
        "immutable-provider",
    ],
)
def test_dependency_preparation_rejects_protected_environment(
    tmp_path,
    dependency_files,
    layout,
):
    files = dependency_files
    if layout == "sibling-target":
        files.site.rename(tmp_path / "host-selected")
        files.site = tmp_path / "host-selected"
    if layout in {"conda-native", "system"}:
        files.site.rename(files.prefix / "site-packages")
        files.site = files.prefix / "site-packages"
        (files.prefix / "pyvenv.cfg").unlink()
        if layout == "conda-native":
            (files.prefix / "conda-meta").mkdir()
    immutable = ()
    if layout == "bundle":
        immutable = (files.site,)
    elif layout == "immutable-provider":
        bundled = tmp_path / "bundle/site"
        shutil.copytree(files.site, bundled)
        immutable = (bundled,)
    snapshot = _dependency_snapshot(files)
    context = DependencyEnvironmentContext(
        snapshot.executable,
        ROOT / "src",
        (files.site,),
        (
            files.site.parent / "other"
            if layout == "sibling-target"
            else files.site
        ),
        immutable,
    )
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("sample-shared-sdk==1.0\n")
    args = files.directory, snapshot, ["sample-shared-sdk==1.0"]
    before = _inventory(tmp_path)
    with pytest.raises(
        SharedDependencyError,
        match="bundled|environment-managed",
    ) as error:
        DependencyUpgradeManager._prepare_resolution(
            *args,
            requirements,
            context,
        )
    assert error.value.reason_code == "DEPENDENCY_ENVIRONMENT_PROTECTED"
    assert _inventory(tmp_path) == before
    wheels = files.directory / "wheels"
    wheels.mkdir()
    shutil.copy2(files.wheel, wheels / files.wheel.name)
    before = _inventory(tmp_path)
    with pytest.raises(
        RuntimeError,
        match="DEPENDENCY_ENVIRONMENT_PROTECTED|bundled",
    ):
        DependencyUpgradeManager._prepare_payload(*args, files.site, context)
    assert _inventory(tmp_path) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["install", "upgrade"])
@pytest.mark.parametrize(
    "case",
    [
        "unrelated",
        "direct",
        "transitive",
        "resolved",
        "excluded",
        "collision",
        "duplicate",
    ],
)
async def test_bundled_incomplete_metadata_checks_only_needed_providers(
    tmp_path,
    monkeypatch,
    dependency_files,
    entry,
    case,
):
    from qwenpaw.plugins.loader import PluginLoader
    from qwenpaw.plugins.execution.errors import ProtocolValidationError
    from qwenpaw.plugins.wheel_additions import validate_additions
    from .test_manifest_dependencies import write_wheel

    files = dependency_files
    snapshot = _dependency_snapshot(files)
    bundled = tmp_path / "bundle/site"
    (bundled / "qoder_agent_sdk-1.0.9.dist-info/licenses").mkdir(parents=True)
    if case == "duplicate":
        for version in ("1.0", "2.0"):
            info = bundled / f"duplicate-{version}.dist-info"
            info.mkdir()
            (info / "METADATA").write_text(
                f"Name: duplicate\nVersion: {version}\n",
            )
    if case == "transitive":
        snapshot.distributions["sample-shared-sdk"]["requires_dist"] = (
            "qoder-agent-sdk",
        )
    if case == "collision":
        (bundled / "fresh_helper.py").write_text("VALUE = 'bundled'\n")
    context = DependencyEnvironmentContext(
        snapshot.executable,
        ROOT / "src",
        (files.site, bundled),
        files.site,
        (bundled,),
    )
    requirements = [
        "sample-shared-sdk==1.0"
        if entry == "upgrade"
        else "sample-shared-sdk>=0.5",
    ]
    requirements.append("fresh-helper")
    if case == "direct":
        requirements.append("qoder-agent-sdk")
    if case == "excluded":
        requirements.append('qoder-agent-sdk; python_version < "2"')
    source = tmp_path / "plugin"
    source.mkdir()
    declaration = source / "requirements.txt"
    declaration.write_text("\n".join(requirements) + "\n")
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    helper = write_wheel(
        fresh,
        "fresh-helper",
        metadata_headers="Requires-Dist: qoder-agent-sdk\n"
        if case == "resolved"
        else "",
    )
    wheels = [helper]
    if case == "resolved":
        wheels.append(
            _local_dependency_wheel(
                tmp_path / "resolved",
                "qoder-agent-sdk",
                "2.0",
                {"qoder_agent_sdk.py": b"VALUE = 2\n"},
            ),
        )
    before = _inventory(bundled), _inventory(files.site)
    reached = []

    async def run(command, _plugin_id):
        reached.append("resolver")
        destination = Path(command[command.index("--wheel-dir") + 1])
        for wheel in wheels:
            shutil.copy2(wheel, destination / wheel.name)
        return subprocess.CompletedProcess(command, 0, "", "")

    async def validate(_process, _spec, **kwargs):
        # Exercise the real archive/import collision check at the write gate.
        reached.append("gate")
        with validate_additions(
            kwargs["wheels"],
            replace(
                snapshot,
                sites=(*snapshot.sites, *map(str, kwargs["collision_sites"])),
            ),
            files.site,
        )[0]:
            pass

    async def prepare():
        if entry == "install":
            loader = PluginLoader([])
            monkeypatch.setattr(loader, "_run_dependency_install_command", run)
            monkeypatch.setattr(
                "qwenpaw.plugins.loader.require_pip",
                lambda *_args, **_kwargs: True,
            )
            monkeypatch.setattr(
                "qwenpaw.plugins.dependency_gate.prepare_shared_dependencies",
                validate,
            )
            await loader._acquire_dependency_wheels(
                SimpleNamespace(),
                SimpleNamespace(
                    python_executable=snapshot.executable,
                    code_root=source,
                ),
                snapshot,
                files.site,
                "test-metadata",
                declaration,
                dependency_context=context,
            )
        else:
            DependencyUpgradeManager._prepare_resolution(
                files.directory,
                snapshot,
                requirements,
                declaration,
                context,
            )
            reached.append("resolver")
            for wheel in (files.wheel, *wheels):
                shutil.copy2(wheel, files.directory / "wheels" / wheel.name)
            DependencyUpgradeManager._prepare_payload(
                files.directory,
                snapshot,
                requirements,
                files.site,
                context,
            )

    errors = {
        "direct": "DEPENDENCY_METADATA_INVALID",
        "transitive": "DEPENDENCY_METADATA_INVALID",
        "resolved": "DEPENDENCY_METADATA_INVALID",
        "duplicate": "DEPENDENCY_ENVIRONMENT_AMBIGUOUS",
        "collision": "DEPENDENCY_RESTART_REQUIRED",
    }
    if case in errors:
        with pytest.raises(ProtocolValidationError, match=errors[case]):
            await prepare()
        assert bool(reached) == (case in {"resolved", "collision"})
    else:
        await prepare()
        assert "resolver" in reached
    assert (_inventory(bundled), _inventory(files.site)) == before


@pytest.mark.parametrize("scripts", ["bin", "Scripts"])
def test_overlay_rejects_record_outside_target(
    tmp_path,
    dependency_files,
    scripts,
):
    files = dependency_files
    launcher = files.prefix / scripts / "sdk"
    launcher.parent.mkdir()
    launcher.write_bytes(b"old launcher\x00")
    record = files.site / "sample_shared_sdk-0.5.dist-info/RECORD"
    with record.open("a") as stream:
        stream.write(
            Path(os.path.relpath(launcher, files.site)).as_posix() + ",,\n",
        )
    snapshot = _dependency_snapshot(files)
    context = DependencyEnvironmentContext(
        snapshot.executable,
        ROOT / "src",
        (files.site,),
        files.site,
        (),
    )
    wheels = files.directory / "wheels"
    wheels.mkdir()
    shutil.copy2(files.wheel, wheels / files.wheel.name)
    before = _inventory(tmp_path)
    with pytest.raises(RuntimeError, match="DEPENDENCY_PLAN_UNVERIFIED"):
        DependencyUpgradeManager._prepare_payload(
            files.directory,
            snapshot,
            ["sample-shared-sdk==1.0"],
            files.site,
            context,
        )
    assert _inventory(tmp_path) == before


def test_conda_overlay_replaces_provider(dependency_files):
    files = dependency_files
    (files.prefix / "conda-meta").mkdir()
    operation = _prepare_dependency_operation(files)
    publish(files.directory, operation)
    assert files.module.read_text() == "VALUE = '1.0'\n"
    assert not (files.site / "sample_shared_sdk-0.5.dist-info").exists()
    assert (files.site / "sample_shared_sdk-1.0.dist-info/RECORD").is_file()
    assert (files.site / "neighbor.txt").read_bytes() == b"unowned\x00"


def test_explicit_target_prepares_payload(tmp_path, dependency_files):
    files = dependency_files
    files.site.rename(tmp_path / "host-selected")
    files.site = tmp_path / "host-selected"
    old = _local_dependency_wheel(
        tmp_path / "old-compatible",
        "compatible-sdk",
        "1.0",
        {"compatible_sdk.py": b"VALUE = 1\n"},
    )
    new = _local_dependency_wheel(
        tmp_path / "new-compatible",
        "compatible-sdk",
        "2.0",
        {"compatible_sdk.py": b"VALUE = 2\n"},
    )
    with zipfile.ZipFile(old) as archive:
        archive.extractall(files.site)
    operation = _prepare_dependency_operation(
        files,
        extra_wheels=(new,),
        requirements="sample-shared-sdk==1.0\ncompatible-sdk>=1\n",
    )
    assert [row["name"] for row in operation["changes"]] == [
        "sample-shared-sdk",
    ]
    assert operation["proposed"]["compatible-sdk"]["version"] == "1.0"
    assert not any(
        "compatible_sdk" in path for path in operation["payload"]["new"]
    )


def test_policy_change_blocks_verify_and_publish(tmp_path, dependency_files):
    files = dependency_files
    files.site.rename(files.prefix / "site-packages")
    files.site = files.prefix / "site-packages"
    operation = _prepare_dependency_operation(files)
    (files.prefix / "conda-meta").mkdir()
    before = _inventory(tmp_path)
    assert not maintenance.repair_marker(files.site).exists()
    for write in (verify_payload, publish):
        with pytest.raises(
            RuntimeError,
            match="DEPENDENCY_ENVIRONMENT_PROTECTED",
        ):
            write(files.directory, operation)
        assert _inventory(tmp_path) == before
        assert not maintenance.repair_marker(files.site).exists()


@pytest.mark.parametrize(
    ("scripts", "file_backed_record"),
    [("bin", False), ("Scripts", False), ("bin", True)],
)
def test_native_launcher_publish_and_exact_rollback(
    tmp_path,
    monkeypatch,
    dependency_files,
    scripts,
    file_backed_record,
):
    if file_backed_record:
        monkeypatch.setattr(
            "qwenpaw.plugins.wheel_additions._IN_MEMORY_BYTES",
            128,
        )
    files = dependency_files
    files.site.rename(files.prefix / "site-packages")
    files.site = files.prefix / "site-packages"
    files.module = files.site / files.module.name
    launcher = files.prefix / scripts / "sdk.py"
    launcher.parent.mkdir()
    launcher.write_bytes(b"#!/synthetic/python\nprint('old launcher')\n")
    launcher.chmod(0o751)
    launcher_mode = stat.S_IMODE(launcher.stat().st_mode)
    record = files.site / "sample_shared_sdk-0.5.dist-info/RECORD"
    with record.open("a") as stream:
        stream.write(
            Path(os.path.relpath(launcher, files.site)).as_posix() + ",,\n",
        )
    precache = launcher.parent / "__pycache__/sdk.cpython-313.pyc"
    py_compile.compile(str(launcher), cfile=str(precache), doraise=True)
    precache.chmod(0o600)
    # Case alias ownership must pass a real aliased prefix into the resolver.
    alias = files.prefix.with_name("PYTHON")
    if scripts == "bin" and alias.exists() and alias.samefile(files.prefix):
        owned = _owned(
            _dependency_snapshot(files).distributions["sample-shared-sdk"],
            alias,
        )
        assert str(maintenance.canonical(launcher)) in owned
        files.prefix = alias
    operation = _prepare_dependency_operation(files)
    cache = launcher.parent / "__pycache__/sdk.cpython-313.opt-1.pyc"
    py_compile.compile(
        str(launcher),
        cfile=str(cache),
        doraise=True,
        optimize=1,
    )
    cache.chmod(0o640)
    before = _inventory(files.prefix)
    publish(files.directory, operation)
    assert files.module.read_text() == "VALUE = '1.0'\n"
    assert not (files.site / "sample_shared_sdk-0.5.dist-info").exists()
    assert (
        launcher.read_bytes()
        == b"#!/synthetic/python\nprint('old launcher')\n"
    )
    assert stat.S_IMODE(launcher.stat().st_mode) == launcher_mode
    record = files.site / "sample_shared_sdk-1.0.dist-info/RECORD"
    assert (
        sum(
            (files.site / row[0]).samefile(launcher)
            for row in csv.reader(record.read_text().splitlines())
        )
        == 1
    )
    assert not cache.exists() and not precache.exists()
    assert (files.site / "neighbor.txt").read_bytes() == b"unowned\x00"
    rollback(files.directory)
    assert _inventory(files.prefix) == before


@pytest.mark.parametrize("verified_owner", [True, False])
def test_upgrade_preserves_launcher_owned_by_unchanged_package(
    dependency_files,
    verified_owner,
):
    files = dependency_files
    files.site.rename(files.prefix / "site-packages")
    files.site = files.prefix / "site-packages"
    launcher = files.prefix / ("Scripts" if os.name == "nt" else "bin") / "sdk"
    launcher.parent.mkdir()
    content = b"launcher installed by the unchanged package"
    launcher.write_bytes(content)
    relative = Path(os.path.relpath(launcher, files.site)).as_posix()

    def record_row(data):
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest())
        return f"{relative},sha256={digest.decode().rstrip('=')},{len(data)}\n"

    old_record = files.site / "sample_shared_sdk-0.5.dist-info/RECORD"
    with old_record.open("a", encoding="utf-8") as stream:
        stream.write(record_row(b"overwritten launch script"))
    unchanged_record = files.site / "certifi-2026.10.19.dist-info/RECORD"
    with unchanged_record.open("a", encoding="utf-8") as stream:
        stream.write(record_row(content if verified_owner else b"other bytes"))

    before = _inventory(files.prefix)
    if not verified_owner:
        with pytest.raises(RuntimeError, match="file differs from RECORD"):
            _prepare_dependency_operation(files)
        assert _inventory(files.prefix) == before
        return

    operation = _prepare_dependency_operation(files)
    path = str(maintenance.canonical(launcher))
    assert path not in operation["payload"]["old"]
    assert path not in operation["payload"]["new"]
    publish(files.directory, operation)
    assert launcher.read_bytes() == content
    assert not old_record.exists()
    assert unchanged_record.is_file()
    rollback(files.directory)
    assert _inventory(files.prefix) == before


@pytest.mark.parametrize("late_cache", [False, True])
def test_pip_record_cache_publish_and_exact_rollback(
    tmp_path,
    dependency_files,
    late_cache,
):
    files = dependency_files
    files.site.rename(files.prefix / "site-packages")
    files.site = files.prefix / "site-packages"
    (files.site / "sample_shared_sdk.py").unlink()
    shutil.rmtree(files.site / "sample_shared_sdk-0.5.dist-info")
    module_path = "sample_shared_sdk/__init__.py"
    old = _local_dependency_wheel(
        tmp_path / "old",
        "sample-shared-sdk",
        "0.5",
        {module_path: b"VALUE = '0.5'\n"},
    )
    installed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            "--disable-pip-version-check",
            "--target",
            str(files.site),
            str(old),
        ],
        capture_output=True,
        text=True,
    )
    assert installed.returncode == 0, installed.stderr
    record = files.site / "sample_shared_sdk-0.5.dist-info/RECORD"
    pip_record = record.read_bytes()
    cache_rows = [
        row
        for row in csv.reader(pip_record.decode().splitlines())
        if row[0].endswith(".pyc")
    ]
    assert len(cache_rows) == 1
    cache = files.site / cache_rows[0][0]
    assert cache.is_file()
    if late_cache:
        cache.unlink()
    else:
        cache.chmod(0o600)
    files.module = files.site / module_path
    files.module.chmod(0o640)
    files.wheel = _local_dependency_wheel(
        tmp_path / "package-new",
        "sample-shared-sdk",
        "1.0",
        {module_path: b"VALUE = '1.0'\n"},
    )
    neighbor_mode = stat.S_IMODE((files.site / "neighbor.txt").stat().st_mode)
    operation = _prepare_dependency_operation(files)
    if late_cache:
        py_compile.compile(str(files.module), doraise=True)
        cache.chmod(0o600)
    assert cache.is_file() and record.read_bytes() == pip_record
    before = _inventory(files.prefix)
    publish(files.directory, operation)
    assert files.module.read_text() == "VALUE = '1.0'\n"
    assert not (files.site / "sample_shared_sdk-0.5.dist-info").exists()
    assert (files.site / "sample_shared_sdk-1.0.dist-info/RECORD").is_file()
    assert not cache.exists()
    assert (files.site / "neighbor.txt").read_bytes() == b"unowned\x00"
    assert (
        stat.S_IMODE((files.site / "neighbor.txt").stat().st_mode)
        == neighbor_mode
    )
    rollback(files.directory)
    assert _inventory(files.prefix) == before


def test_record_rejects_duplicate_installed_ownership(dependency_files):
    files = dependency_files
    row = _dependency_snapshot(files).distributions["sample-shared-sdk"]
    with (files.site / "sample_shared_sdk-0.5.dist-info/RECORD").open(
        "a",
    ) as stream:
        stream.write("sample_shared_sdk.py,,\n")
    with pytest.raises(RuntimeError, match="duplicate installed ownership"):
        _owned(row, files.prefix)


@pytest_asyncio.fixture
async def staged_upgrade(tmp_path, monkeypatch, request):
    scenario = getattr(request, "param", False)
    broken_source = scenario is True
    shared_reader = scenario == "shared_reader"
    host = await Host.create(tmp_path, monkeypatch)
    site = tmp_path / "plugin_runtime/site"
    site.mkdir(parents=True)
    alias = site.with_name("SITE")
    if alias.exists() and alias.samefile(site):
        site = alias
    host.site = site
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("QWENPAW_PLUGIN_SITE", str(site))
    host.registry.channel_runtime = replace(
        host.registry.channel_runtime,
        dependency_paths=(site,),
        dependency_install_target=site,
    )
    # Keep disjoint installed-consumer coverage and exercise a read consumer
    # sharing the writer environment without a prebuilt full snapshot.
    import json
    from qwenpaw.plugins import python_backend

    independent_site = site if shared_reader else tmp_path / "independent-site"
    independent_site.mkdir(exist_ok=True)
    monkeypatch.setattr(
        python_backend,
        "_host_paths",
        lambda cwd: (str(independent_site),),
    )
    independent = host.installed.parent / "independent-consumer"
    independent.mkdir(parents=True)
    (independent / "plugin.json").write_text(
        json.dumps(
            {
                "id": "independent-consumer",
                "version": "1.0.0",
                "type": "tool",
                "entry": {"backend": "main.py"},
            },
        ),
    )
    (independent / "main.py").write_text(
        "class Plugin:\n    def register(self, api):\n        pass\n"
        "plugin = Plugin()\n",
    )
    assert (independent_site.resolve() == site.resolve()) is shared_reader
    independent_manifest, _ = next(
        (manifest, path)
        for manifest, path in host.loader.discover_plugins()
        if manifest.id == "independent-consumer"
    )
    independent_binding = host.loader.backend_resolver.resolve(
        independent,
        independent_manifest,
    )
    usage = host.registry.dependency_usage
    read_token = usage.declare(
        independent_binding.description.dependency_declaration(),
    )
    assert (
        await independent_binding.backend.admit_existing(
            independent_binding.description,
            usage=usage,
            token=read_token,
        )
        is None
    )
    read_use = next(
        use
        for use in usage.snapshot().uses
        if use.plugin_id == "independent-consumer"
    )
    assert read_use.snapshot is None and read_use.environment is not None
    added_path = tmp_path / "additional-plugin-search-path"
    added_path.mkdir()
    monkeypatch.setattr(
        python_backend,
        "_host_paths",
        lambda cwd: (str(independent_site), str(added_path)),
    )
    (independent / "requirements.txt").write_text(
        "unrelated-missing-sdk>=1\nsample-shared-sdk<1\n",
    )
    old = local_wheel(tmp_path / "old", version="0.5", value="0.5")
    with zipfile.ZipFile(next(old.glob("*.whl"))) as archive:
        archive.extractall(site)
    module = site / "sample_shared_sdk.py"
    module.chmod(0o640)
    (site / "neighbor.txt").write_bytes(b"preserve unrelated bytes\x00")
    before, mode = digest(site), module.stat().st_mode
    source = host.artifact(sdk=True)
    published = tmp_path / "published-sdk"
    if broken_source:
        (source / "sample.py").write_text(
            "from pathlib import Path\n"
            "import sample_shared_sdk as sdk\n"
            f"Path({str(published)!r}).write_text(\n"
            "    sdk.VALUE + '\\n' + Path(sdk.__file__).read_text())\n"
            "raise RuntimeError('new source cannot initialize')\n",
        )
    wheel = next(local_wheel(tmp_path / "new", value="1.0").glob("*.whl"))
    certifi_wheel = local_certifi_wheel(wheel.parent)

    def resolve(command, **kwargs):
        assert "wheel" in command and "install" not in command
        goals = Path(command[command.index("-r") + 1]).read_text()
        assert "unrelated-missing-sdk" not in goals
        target = Path(command[command.index("--wheel-dir") + 1])
        shutil.copy2(wheel, target / wheel.name)
        shutil.copy2(certifi_wheel, target / certifi_wheel.name)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(
        host.loader,
        "_run_subprocess_with_streaming_log",
        resolve,
    )
    try:
        manager = DependencyUpgradeManager(host.loader)
        operation = await manager.stage(source)
        yield SimpleNamespace(
            host=host,
            manager=manager,
            operation=operation,
            site=site,
            module=module,
            before=before,
            mode=mode,
            source=source,
            published=published,
            broken_source=broken_source,
        )
    finally:
        await host.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pending_target",
    [False, True, "embedded", "private-worker"],
)
async def test_shared_change_ignores_disjoint_inactive_runtime(
    staged_upgrade,
    monkeypatch,
    pending_target,
):
    prepared = staged_upgrade
    original_audit = prepared.host.loader._python_backend.audit_dependencies

    async def unavailable(_description):
        pytest.fail("disjoint inactive runtime must not be audited")

    monkeypatch.setattr(
        prepared.host.loader._python_backend,
        "audit_dependencies",
        unavailable,
    )
    operation = await prepared.manager.stage(prepared.source)
    assert operation["status"] == "needs_confirmation"
    assert operation["changes"] == prepared.operation["changes"]

    if pending_target is True:
        from qwenpaw.plugins.dependency_usage import DependencyDeclaration

        usage = prepared.host.registry.dependency_usage
        declaration = DependencyDeclaration("feishu", "parallel", (), None)
        first = usage.declare(declaration)
        try:
            result = await prepared.manager.apply(operation["id"])
            assert result["status"] == "failed"
            assert result["error"]["code"] == "DEPENDENCY_PLAN_STALE"
            reviewed = await prepared.manager.stage(prepared.source)
            second = usage.declare(declaration)
            try:
                result = await prepared.manager.apply(reviewed["id"])
                assert result["status"] == "failed"
                assert result["error"]["code"] == "DEPENDENCY_PLAN_STALE"
                assert prepared.module.read_text() == "VALUE = '0.5'\n"
            finally:
                usage.withdraw(second)
        finally:
            usage.withdraw(first)

    elif pending_target == "embedded":
        from types import ModuleType
        from qwenpaw.plugins import python_backend
        from qwenpaw.plugins.dependency_usage import DependencyDeclaration

        prepared.module.unlink()
        shutil.rmtree(prepared.site / "sample_shared_sdk-0.5.dist-info")
        embedded = prepared.site / "owner/_vendor/sample_shared_sdk.py"
        embedded.parent.mkdir(parents=True)
        embedded.write_text("VALUE = 'old embedded'\n")
        info = prepared.site / "embedded_owner-0.5.dist-info"
        info.mkdir()
        (info / "METADATA").write_text("Name: embedded-owner\nVersion: 0.5\n")
        (info / "RECORD").write_text(
            "owner/_vendor/sample_shared_sdk.py,,\n"
            + f"{info.name}/METADATA,,\n{info.name}/RECORD,,\n",
        )
        module = ModuleType("sample_shared_sdk")
        module.__file__ = str(embedded)
        monkeypatch.setitem(sys.modules, module.__name__, module)
        state = python_backend._host_dependency_state
        monkeypatch.setattr(
            python_backend,
            "_host_dependency_state",
            lambda: (
                state()[0],
                tuple(row for row in state()[1] if row[0] == module.__name__),
            ),
        )
        usage = prepared.host.registry.dependency_usage
        token = usage.declare(
            DependencyDeclaration("shadow-reader", "old", (), None),
        )
        description = SimpleNamespace(
            manifest=SimpleNamespace(id="shadow-reader"),
            source_path=prepared.source,
        )
        await python_backend.PythonBackend.observe_host_dependencies(
            description,
            usage,
            token,
        )
        usage.withdraw(token)
        previous_paths = python_backend._host_paths(os.getcwd())
        monkeypatch.setattr(
            python_backend,
            "_host_paths",
            lambda cwd: (str(prepared.site), *previous_paths),
        )
        monkeypatch.setattr(
            prepared.host.loader._python_backend,
            "audit_dependencies",
            original_audit,
        )
        addition = await prepared.manager.stage(prepared.source)
        assert all(
            row["current_version"] is None for row in addition["changes"]
        )
        assert addition[
            "requires_restart"
        ]  # A new public provider shadows loaded embedded code.
    elif pending_target == "private-worker":
        from qwenpaw.plugins.dependency_usage import DependencyDeclaration
        from qwenpaw.plugins.execution.dependencies import observe_dependencies
        from qwenpaw.plugins.ownership import RuntimeKey, RuntimeStopReceipt

        usage = prepared.host.registry.dependency_usage
        owners = prepared.host.registry.runtime_owners
        independent = prepared.host.installed.parent / "independent-consumer"
        private_site = prepared.host.root / "independent-site"
        wheel = next(
            local_wheel(
                prepared.host.root / "private-wheel",
                version="0.5",
            ).glob("*.whl"),
        )
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(private_site)
        native = str(
            Path(sys.prefix)
            / (
                "Lib/site-packages"
                if os.name == "nt"
                else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
            ),
        )
        evidence = observe_dependencies(
            {
                "mode": "probe",
                "code_root": independent,
                "_audit_sites": (native, private_site),
                "_requirements": ("sample-shared-sdk<1",),
            },
        )
        token = usage.declare(
            DependencyDeclaration(
                "independent-consumer",
                "running-private",
                ("sample-shared-sdk<1",),
                None,
            ),
        )
        usage.refine(token, evidence)
        lease = owners.reserve(
            "independent-consumer",
            RuntimeKey("channel", "private", "workspace"),
            independent,
            instance_id="private",
        )
        owners.attach(lease, lambda: RuntimeStopReceipt(True, "TEST_STOPPED"))
        usage.bind(lease, token)
        try:
            fresh = await prepared.manager.stage(prepared.source)
            assert not any(
                row["plugin_id"] == "independent-consumer"
                for row in fresh["affected_instances"]
            )
        finally:
            await owners.stop(lease)
            usage.withdraw(token)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "staged_upgrade",
    [False, True, "shared_reader"],
    indirect=True,
)
async def test_shared_upgrade_replaces_provider_or_restores_exact_old_tree(
    staged_upgrade,
):
    prepared = staged_upgrade
    host, manager, operation = (
        prepared.host,
        prepared.manager,
        prepared.operation,
    )
    site, module, before = prepared.site, prepared.module, prepared.before
    mode, source, published = (
        prepared.mode,
        prepared.source,
        prepared.published,
    )
    broken_source = prepared.broken_source
    assert operation["status"] == "needs_confirmation"
    assert operation["changes"] == [
        {
            "name": "sample-shared-sdk",
            "current_version": "0.5",
            "target_version": "1.0",
        },
    ]
    assert digest(site) == before and not operation["requires_restart"]
    assert not published.exists()
    result = await manager.apply(operation["id"])
    if broken_source:
        assert result["status"] == "failed", result
        assert result["error"]["code"] == "DEPENDENCY_UPGRADE_FAILED", result
        assert published.read_text() == "1.0\nVALUE = '1.0'\n"
        assert digest(site) == before and module.stat().st_mode == mode
        assert not host.installed.exists()
    else:
        assert result["status"] == "succeeded", result
        assert module.read_text() == "VALUE = '1.0'\n"
        assert not (site / "sample_shared_sdk-0.5.dist-info").exists()
        assert (site / "sample_shared_sdk-1.0.dist-info/RECORD").is_file()
        assert (host.installed / "sample.py").read_bytes() == (
            source / "sample.py"
        ).read_bytes()
        assert (await manager.apply(operation["id"])) == result
    assert (site / "neighbor.txt").read_bytes() == (
        b"preserve unrelated bytes\x00"
    )
    from qwenpaw.plugins.dependency_usage import DependencyDeclaration

    usage = host.registry.dependency_usage
    unknown = usage.declare(
        DependencyDeclaration("unknown-host", "unknown", (), None),
    )
    usage.observe_host(unknown, None)
    usage.withdraw(unknown)
    if broken_source:
        retry = await manager.stage(source)
        assert retry[
            "requires_restart"
        ]  # Unknown live host use requires offline replacement.
        approved = await manager.apply(retry["id"])
        assert approved["status"] == "waiting_restart"
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                "import asyncio,sys;sys.path.insert(0,sys.argv[1]);"
                "from qwenpaw.plugins.dependency_upgrade import continue_operation;"
                "asyncio.run(continue_operation(sys.argv[2],preflight=True))",
                str(ROOT / "src"),
                str(manager._directory(retry["id"])),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stderr
    else:
        with pytest.raises(
            SharedDependencyError,
            match="No dependency replacement",
        ):
            await manager.stage(source)


@pytest.mark.asyncio
async def test_cancelled_late_maintenance_entry_clears_own_marker(
    staged_upgrade,
    monkeypatch,
):
    prepared = staged_upgrade
    manager, site, operation = (
        prepared.manager,
        prepared.site,
        prepared.operation,
    )
    original = maintenance.maintenance_barrier
    started, release = threading.Event(), threading.Event()
    requested = asyncio.Event()

    @contextmanager
    def blocked_entry(*args, **kwargs):
        with original(*args, **kwargs) as value:
            started.set()
            assert release.wait(3)
            yield value

    def slow_entry(*args, **kwargs):
        # Preparation audits precede this factory call. Measure the controlled
        # maintenance entry only after the operation actually requests it.
        requested.set()
        return blocked_entry(*args, **kwargs)

    monkeypatch.setattr(maintenance, "maintenance_barrier", slow_entry)
    task_capabilities = []

    async def apply():
        try:
            await manager.apply(operation["id"])
        finally:
            task_capabilities.append(maintenance.capability_context.get())

    pending = asyncio.create_task(apply())
    entry_requested = asyncio.create_task(requested.wait())
    try:
        done, _ = await asyncio.wait(
            (pending, entry_requested),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if pending in done:
            await pending  # Preserve an early admission failure's traceback.
            pytest.fail("apply returned before entering maintenance")
        assert await asyncio.to_thread(started.wait, 2)
        assert maintenance.marker(site).exists()
        pending.cancel()
        await asyncio.sleep(0)
        assert not pending.done()
    finally:
        release.set()
        entry_requested.cancel()
        await asyncio.gather(entry_requested, return_exceptions=True)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(pending, 5)
    assert task_capabilities == [""]
    assert not maintenance.marker(site).exists()
    assert manager.status(operation["id"])["retryable"] is True
    assert digest(site) == prepared.before
    assert prepared.module.stat().st_mode == prepared.mode
    assert not prepared.host.installed.exists()
    # The standalone entry still acquires its own writer gates.
    monkeypatch.setattr(maintenance, "maintenance_barrier", original)
    with maintenance.maintenance(
        [site],
        "next-operation",
        "next-capability",
    ):
        maintenance.clear_maintenance([site], operation["id"])
        assert maintenance.marker(site).exists()
    maintenance.clear_maintenance([site], "next-operation")
    assert not maintenance.marker(site).exists()


@pytest.mark.asyncio
async def test_frozen_ordinary_loader_gate_installs_missing_sdk_in_overlay(
    tmp_path,
    monkeypatch,
):
    import importlib
    import json
    import shutil

    from qwenpaw.plugins.channel_bootstrap import (
        resolve_default_channel_runtime,
    )
    from tests.channel_support.host import (
        Host,
        local_certifi_wheel,
        local_wheel,
    )

    monkeypatch.setattr(sys, "path", sys.path.copy())
    host = await Host.create(tmp_path, monkeypatch)
    support, packaged = runtime_layout(tmp_path, monkeypatch)
    (packaged / "sample_shared_sdk.py").unlink()
    shutil.rmtree(packaged / "sample_shared_sdk-1.0.dist-info")
    runtime = resolve_default_channel_runtime()
    host.registry.channel_runtime = runtime
    monkeypatch.setenv(
        "QWENPAW_PLUGIN_SITE",
        str(runtime.dependency_install_target),
    )
    source = tmp_path / "ordinary-plugin"
    source.mkdir()
    (source / "requirements.txt").write_text(
        "sample-shared-sdk==1.0\nsample-namespace-one==1.0\n"
        "sample-namespace-two==1.0\n",
    )
    (source / "plugin.json").write_text(
        json.dumps(
            {
                "id": "ordinary-plugin",
                "version": "1.0.0",
                "entry": {"backend": "main.py"},
            },
        ),
    )
    (source / "main.py").write_text(
        "import sample_shared_sdk\n"
        "from sample_namespace import one, two\n"
        "class Plugin:\n"
        "    def register(self, api): pass\n"
        "    def sdk_value(self): return sample_shared_sdk.VALUE\n"
        "    def namespace_value(self): return one.VALUE + two.VALUE\n"
        "plugin = Plugin()\n",
    )
    wheels = local_wheel(tmp_path / "wheels")
    for name in ("one", "two"):
        _local_dependency_wheel(
            wheels,
            f"sample-namespace-{name}",
            "1.0",
            {f"sample_namespace/{name}.py": f"VALUE = {name!r}\n".encode()},
        )
    local_certifi_wheel(wheels)
    for name, value in {
        "PIP_NO_INDEX": "1",
        "PIP_FIND_LINKS": str(wheels),
        "PIP_NO_CACHE_DIR": "1",
        "PIP_CONFIG_FILE": os.devnull,
    }.items():
        monkeypatch.setenv(name, value)
    from qwenpaw.plugins.dependency_maintenance import marker, repair_marker
    from qwenpaw.plugins.dependency_context import DependencyEnvironmentContext
    from qwenpaw.plugins.install_lock import environment_install_lock_path

    resources = support.parent

    def bundle_inventory():
        # Signing covers the whole resource tree, including empty directories
        # and coordination sidecars beside the packaged dependency sites.
        return {
            path.relative_to(resources).as_posix(): (
                ("symlink", os.readlink(path))
                if path.is_symlink()
                else (
                    ("directory", None)
                    if path.is_dir()
                    else ("file", path.read_bytes())
                )
            )
            for path in resources.rglob("*")
        }

    for site in runtime.dependency_paths:
        for path in (
            environment_install_lock_path(site),
            marker(site),
            repair_marker(site),
        ):
            assert not path.is_relative_to(resources)
    native_site = Path(runtime.python_executable).parent.parent / (
        "Lib/site-packages"
        if os.name == "nt"
        else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    )
    context = DependencyEnvironmentContext.from_runtime(runtime)
    assert context.protected(native_site)
    assert not context.protected(runtime.dependency_install_target)

    before = bundle_inventory()
    try:
        absent = await host.loader._ensure_dependencies_installed(
            source,
            "ordinary-plugin",
            allow_install=False,
        )
        assert not absent.already_satisfied and absent.missing
        record = await host.loader.load_plugin_from_path(source)
        assert record.status == "active", record.diagnostics
        assert record.instance.sdk_value() == "offline-sdk"
        assert record.instance.namespace_value() == "onetwo"
        sdk = importlib.import_module("sample_shared_sdk")
        assert sdk.VALUE == "offline-sdk"
        assert Path(sdk.__file__).parent == runtime.dependency_install_target
        assert (
            runtime.dependency_install_target
            / ("sample_shared_sdk-1.0.dist-info/RECORD")
        ).is_file()
        checked = await host.loader._ensure_dependencies_installed(
            source,
            "ordinary-plugin",
            allow_install=False,
        )
        assert checked.already_satisfied and not checked.missing
        assert bundle_inventory() == before
    finally:
        try:
            if host.loader.get_loaded_plugin("ordinary-plugin") is not None:
                await host.loader.unload_plugin("ordinary-plugin")
        finally:
            sys.modules.pop("sample_shared_sdk", None)
            for name in (
                "sample_namespace",
                "sample_namespace.one",
                "sample_namespace.two",
            ):
                sys.modules.pop(name, None)
            importlib.invalidate_caches()
            await host.close()
    assert bundle_inventory() == before


def test_executor_inspection_preserves_immutable_support_tree(tmp_path):
    import shutil
    import packaging
    from qwenpaw.plugins.dependency_context import DependencyEnvironmentContext

    support = tmp_path / "Bundle.app/Contents/Resources/site"
    support.mkdir(parents=True)
    shutil.copytree(
        Path(packaging.__file__).parent,
        support / "packaging",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    before = {
        p.relative_to(support): p.read_bytes()
        for p in support.rglob("*")
        if p.is_file()
    }
    context = DependencyEnvironmentContext(
        sys.executable,
        support,
        (support,),
        None,
        (support,),
    )
    assert context.inspect_executor()
    after = {
        p.relative_to(support): p.read_bytes()
        for p in support.rglob("*")
        if p.is_file()
    }
    assert set(after) == set(before)
    assert all(after[path] == value for path, value in before.items())


def test_offline_maintenance_launch_uses_authenticated_plan(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.plugins.dependency_upgrade import DependencyUpgradeManager

    manager = DependencyUpgradeManager(SimpleNamespace())
    operation = {
        "id": "a" * 32,
        "status": "waiting_restart",
        "approved": True,
        "worker_python": "/retained/python",
    }
    reads = []

    def authenticated_read(operation_id):
        reads.append(operation_id)
        return dict(operation)

    monkeypatch.setattr(manager, "_directory", lambda _: tmp_path)
    monkeypatch.setattr(manager, "_read", authenticated_read)
    starts = []

    def start(command, **options):
        assert not options["stdout"].closed
        starts.append((command, options))
        return SimpleNamespace(pid=123)

    monkeypatch.setattr(subprocess, "Popen", start)
    result = manager.start_maintenance_worker(operation["id"])
    assert reads == [operation["id"]]
    command, options = starts[0]
    assert command == [
        "/retained/python",
        "-I",
        "-B",
        "-S",
        str(tmp_path / "worker" / "dependency_worker.py"),
    ]
    assert options["stdout"].closed
    assert options["stdin"] == subprocess.DEVNULL
    assert result["status"] == "waiting_restart"
    assert "CLI exits" in result["message"]
    assert "worker_python" not in result
    operation["approved"] = False
    with pytest.raises(RuntimeError, match="not awaiting maintenance"):
        manager.start_maintenance_worker(operation["id"])
    assert len(starts) == 1
