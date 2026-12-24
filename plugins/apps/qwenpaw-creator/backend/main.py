# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=wrong-import-order,wrong-import-position,ungrouped-imports
"""QwenPaw Creator — PawApp backend entry point.

Exports a :class:`PawApp` instance named ``app`` (also aliased as
``plugin``) which the PluginLoader discovers and registers. All Creator
REST routes are mounted under ``/api/qwenpaw-creator`` via the PawApp
router prefix contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import os
import sys
import time
from functools import partial
from pathlib import Path

from qwenpaw.pawapp import PawApp
from qwenpaw.utils.io_utils import run_sync_io

logger = logging.getLogger("qwenpaw").getChild("plugin.qwenpaw_creator")

BACKEND_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = BACKEND_DIR.parent

# 宿主 PluginLoader 会把加载失败异常的可读文本写入 record.diagnostics
# （Apps 页可见）。这里只负责把"缺了什么、怎么修"补进异常文案，
# 不依赖也不修改宿主代码。
_CREATOR_REMEDIATION = (
    "请先重启 QwenPaw；若仍失败，在 Apps（设置 → 工具）中对 "
    "QwenPaw Creator 执行修复或重新安装：插件加载时会自动安装 "
    "plugin.json 声明的 Python 依赖。"
)


def _declared_dependencies() -> list[str]:
    """Plugin.json 声明的 Python 依赖（唯一事实来源）。"""

    try:
        manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text("utf-8"))
    except Exception:  # noqa: BLE001 - diagnostics must never fail loading
        return []
    dependencies = manifest.get("dependencies")
    if not isinstance(dependencies, list):
        return []
    return [str(item).strip() for item in dependencies if str(item).strip()]


def _dependency_gaps() -> list[str]:
    """本解释器找不到的已声明依赖，尽力而为，绝不影响加载。"""

    gaps: list[str] = []
    for name in _declared_dependencies():
        try:
            available = importlib.util.find_spec(name.replace("-", "_"))
        except (ImportError, ValueError):
            available = None
        if available is None:
            gaps.append(name)
    return gaps


def _load_failure_message(exc: BaseException) -> str:
    """组装可执行的加载失败原因，供宿主写入插件诊断。"""

    reason = str(exc) or type(exc).__name__
    parts = [f"QwenPaw Creator 后端加载自检失败：{reason}"]
    gaps = _dependency_gaps()
    if gaps:
        parts.append("缺少 Python 依赖：" + "、".join(gaps))
    parts.append(_CREATOR_REMEDIATION)
    return "；".join(parts)


if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from utils.env import load_project_env  # noqa: E402

load_project_env()

try:
    from utils.io_pool import configure_io_thread_pool  # noqa: E402
    from api.router import router as creator_router  # noqa: E402
    from api.file_asset_routes import (  # noqa: E402
        drain_remote_ingest_tasks,
        reset_remote_ingest_admission,
    )
    from api.file_execution_routes import (  # noqa: E402
        drain_timeline_render_jobs,
    )
    from services.file_agent_runtime.registry import (  # noqa: E402
        start_creator_agent_runtime,
        stop_creator_agent_runtime,
    )
    from services.media_files import (  # noqa: E402
        shutdown_file_media_execution_services,
        start_file_media_execution_services,
    )
    from services.media_files.motion_engine import (  # noqa: E402
        ensure_vendor_libs,
    )
    from services.media_files.local_execution import (  # noqa: E402
        reconcile_edit_timelines_across_projects,
    )
    from services.media_files.segment_continuity import (  # noqa: E402
        sweep_orphaned_continuity,
    )
    from services.media_files.task_scratch import (  # noqa: E402
        budget_from_environment,
        release_orphaned_scratch,
    )
    from services.observability import mem_probe, trace_event  # noqa: E402
    from services.project_files.facade import (  # noqa: E402
        CreatorFileServices,
        clear_creator_file_service_registry,
        creator_file_services,
        mark_recovery_failed,
        mark_runtime_preparing,
        preparing_file_services,
    )
    from services.project_files.transaction_gc import (  # noqa: E402
        collect_terminal_transactions,
    )
    from services.runtime_files.runtime_dependencies import (  # noqa: E402
        CreatorBinaryDependencyError,
        ensure_creator_runtime_dependencies,
    )
    from services.runtime_files.session_elision import (  # noqa: E402
        elide_stored_conversations,
    )
    from services.storage_root import (  # noqa: E402
        CreatorDataRootError,
        require_creator_data_root,
    )
    from services.source_analysis import (  # noqa: E402
        recover_interrupted_source_analysis,
        shutdown_source_analysis_services,
    )
    from services.media.source_memory import (  # noqa: E402
        recover_interrupted_source_memory,
    )
    from services.media.source_observation import (  # noqa: E402
        drain_source_observation_services,
        recover_interrupted_source_observations,
    )
    from services.media.source_video_reader import (  # noqa: E402
        drain_source_video_reader_services,
        recover_interrupted_source_video_reads,
    )
    from utils.logger import configure_creator_file_logging  # noqa: E402
except ModuleNotFoundError as load_exc:
    # 依赖缺失时后端模块无法导入，宿主只会看到一句
    # "No module named ..."；补上缺失清单与修复路径后再抛出，
    # PluginLoader 会将 str(exc) 原样写入 record.diagnostics。
    raise RuntimeError(_load_failure_message(load_exc)) from load_exc


def configure_creator_runtime_environment(
    *,
    working_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Provision Creator paths below QwenPaw's working directory by default.

    Explicit environment values remain authoritative, but they must preserve
    the backend's absolute external-root contract and keep model configuration
    inside the selected Creator data root.
    """

    if working_dir is None:
        from qwenpaw.constant import WORKING_DIR

        working_dir = Path(WORKING_DIR)

    configured_root = os.environ.get("CREATOR_DATA_ROOT", "").strip()
    data_root = (
        Path(configured_root).expanduser()
        if configured_root
        else working_dir / "creator-runtime"
    )
    if not data_root.is_absolute():
        raise CreatorDataRootError(
            "CREATOR_DATA_ROOT must be an absolute path",
        )
    data_root = data_root.resolve(strict=False)

    configured_model_path = os.environ.get(
        "CREATOR_MODEL_CONFIG_PATH",
        "",
    ).strip()
    model_config_path = (
        Path(configured_model_path).expanduser()
        if configured_model_path
        else data_root / "config" / "model_config.json"
    )
    if not model_config_path.is_absolute():
        raise CreatorDataRootError(
            "CREATOR_MODEL_CONFIG_PATH must be an absolute path",
        )
    model_config_path = model_config_path.resolve(strict=False)
    if not model_config_path.is_relative_to(data_root):
        raise CreatorDataRootError(
            "CREATOR_MODEL_CONFIG_PATH must be inside CREATOR_DATA_ROOT",
        )

    data_root.mkdir(parents=True, exist_ok=True)
    model_config_path.parent.mkdir(parents=True, exist_ok=True)
    os.environ["CREATOR_DATA_ROOT"] = str(data_root)
    os.environ["CREATOR_MODEL_CONFIG_PATH"] = str(model_config_path)
    configured_binary_dir = os.environ.get("CREATOR_BINARY_DIR", "").strip()
    if configured_binary_dir:
        binary_dir = Path(configured_binary_dir).expanduser()
        if not binary_dir.is_absolute():
            raise CreatorDataRootError(
                "CREATOR_BINARY_DIR must be an absolute path",
            )
        binary_dir = binary_dir.resolve(strict=False)
    else:
        binary_dir = data_root / "runtime-tools" / "bin"
    binary_dir.mkdir(parents=True, exist_ok=True)
    os.environ["CREATOR_BINARY_DIR"] = str(binary_dir)
    return data_root, model_config_path


app = PawApp("QwenPaw Creator", app_id="qwenpaw-creator")
app.include_router(creator_router)

# Creator file runtime handle kept for the lifetime of the app.
_file_services: CreatorFileServices | None = None

# A background maintenance pass has to be referenced or the loop may collect it
# mid-sweep.
_maintenance_task: "asyncio.Task[None] | None" = None

# Boot-time Project/Review recovery runs here *after* the plugin is active, so
# a slow tree cannot blow the host startup budget.  Referenced to keep it alive
# and to cancel it cleanly on shutdown.
_recovery_task: "asyncio.Task[None] | None" = None

# Long enough for recovery and the first page to settle, short enough that a
# customer's reclaimed space arrives while they are still looking at the list.
_MAINTENANCE_DELAY_SECONDS = 20.0


async def _sweep_orphaned_scratch(
    services: CreatorFileServices,
    budget,
) -> None:
    """Collect scratch a killed process left behind, without gating startup.

    A finished Task releases its own scratch through the execution store the
    moment it turns terminal, so this is only a safety net for the window
    between materialize and release; everything it cannot prove finished stays.
    """

    try:
        sweep = await asyncio.to_thread(
            partial(release_orphaned_scratch, services, budget=budget),
        )
    except Exception:  # noqa: BLE001 - cleanup must never gate startup
        logger.warning("orphaned task scratch sweep failed", exc_info=True)
        return
    if sweep.released_directories:
        logger.info(
            "orphaned task scratch released: projects=%s dirs=%s files=%s "
            "bytes=%s stoppedEarly=%s",
            sweep.projects,
            sweep.released_directories,
            sweep.removed_files,
            sweep.removed_bytes,
            sweep.stopped_early,
        )


async def _sweep_orphaned_continuity(
    services: CreatorFileServices,
    budget,
) -> None:
    """Collect segment-continuity extracts idle Projects left behind.

    Active Projects prune their own continuity scratch on every extract;
    this is the safety net for Projects that stopped generating, so their
    last/tail anchors do not linger indefinitely. Best-effort and budget-
    shared with the other sweeps; never gates startup.
    """

    try:
        removed = await asyncio.to_thread(
            partial(sweep_orphaned_continuity, services, budget=budget),
        )
    except Exception:  # noqa: BLE001 - cleanup must never gate startup
        logger.warning("orphaned continuity sweep failed", exc_info=True)
        return
    if removed:
        logger.info(
            "orphaned continuity extracts released: dirs=%s",
            removed,
        )


async def _collect_settled_transactions(
    services: CreatorFileServices,
    budget,
) -> None:
    """Drop commit history no reader can use, without gating startup.

    Runs after the scratch sweep, which stamps the reclaim baseline this sweep
    measures against. Recovery has already reconciled every journal by now, so
    anything still non-terminal is a transaction the next commit must see.
    """

    try:
        sweep = await asyncio.to_thread(
            partial(collect_terminal_transactions, services, budget=budget),
        )
    except Exception:  # noqa: BLE001 - cleanup must never gate startup
        logger.warning("terminal transaction sweep failed", exc_info=True)
        return
    if sweep.removed_transactions:
        logger.info(
            "terminal transactions released: projects=%s swept=%s "
            "transactions=%s bytes=%s stoppedEarly=%s",
            sweep.projects,
            sweep.swept_projects,
            sweep.removed_transactions,
            sweep.removed_bytes,
            sweep.stopped_early,
        )


async def _reconcile_edit_timelines(
    services: CreatorFileServices,
    budget,
) -> None:
    """Cap stale Edit timelines at their media, without waiting for a compose.

    First in the maintenance pass on purpose: it is the one step that fixes
    what the person sees rather than what the disk holds, and it costs a
    ``stat`` per Project once the documents have been through once. A pass
    that cannot finish inside the shared budget simply leaves the rest for
    the next start.

    Takes the registry handle as an argument rather than reading the module
    global: shutdown clears that global while this sweep may still be
    walking Projects, and a half-run pass on ``None`` would be a crash
    instead of the skipped pass it should be.
    """

    try:
        report = await asyncio.to_thread(
            reconcile_edit_timelines_across_projects,
            services,
            budget=budget,
        )
    except Exception:  # noqa: BLE001 - a sweep must never gate the app
        logger.warning("edit timeline reconciliation failed", exc_info=True)
        return
    for failure in report.failures:
        logger.warning("edit timeline reconciliation skipped: %s", failure)
    if report.reconciled_projects:
        logger.info(
            "edit timelines capped to measured media: projects=%s "
            "scanned=%s",
            report.reconciled_projects,
            report.scanned_projects,
        )


async def _run_storage_maintenance(
    services: CreatorFileServices,
) -> None:
    """Free settled history and collapse stale echoes, after the first paint.

    None of this is awaited by the startup hook any more.  Deleting a tree that
    arrived with 24 GB of receipts and scratch is measured in minutes, and a
    boot that waits those minutes looks exactly like a hang to the person who
    just upgraded -- so the pass runs later, on one budget shared by both
    sweeps, and whatever it could not reach is left for the next boot.  The
    conversation collapse reads whole streams and is therefore handed its own
    child process.
    """

    await asyncio.sleep(_MAINTENANCE_DELAY_SECONDS)
    budget = budget_from_environment()

    async def sweep() -> None:
        await _reconcile_edit_timelines(services, budget)
        await _sweep_orphaned_scratch(services, budget)
        await _sweep_orphaned_continuity(services, budget)
        if not budget.stop_requested.is_set():
            await _collect_settled_transactions(services, budget)

    # Cancelling asyncio.to_thread only cancels its awaiter. Signal and join
    # the actual sweeper before shutting down the services that own its data.
    worker = asyncio.create_task(sweep())
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        budget.stop_requested.set()
        await worker
        raise
    await _elide_stored_conversations(services)


async def _elide_stored_conversations(
    services: CreatorFileServices,
) -> None:
    """Collapse legacy project echoes inside stored conversations.

    Where the two sweeps above walk directories, this one reads whole session
    streams, so it hands each stream to a child process: a 606 MB stream costs
    its reader about four times its size, and that bill belongs to a process the
    app can lose without dying with it.  Each pass records where it left every
    file, so the next boot pays a stat instead of a re-read.
    """

    try:
        summary = await elide_stored_conversations(services)
    except Exception:  # noqa: BLE001 - cleanup must never gate the app
        logger.warning("stored conversation elision failed", exc_info=True)
        return
    for failure in summary.failures:
        logger.warning("stored conversation elision failed: %s", failure)
    if summary.oversize_files:
        logger.warning(
            "stored conversations left uncollapsed as too large to risk: "
            "files=%s bytes=%s (raise %s only on an install with the room)",
            summary.oversize_files,
            summary.oversize_bytes,
            "CREATOR_MESSAGE_ELISION_MAX_BYTES",
        )
    if summary.saved_bytes:
        logger.info(
            "stored conversation echoes collapsed: projects=%s files=%s "
            "bytes=%s",
            summary.projects,
            summary.files,
            summary.saved_bytes,
        )


@app.hook("startup", priority=90)
async def _startup() -> None:
    global _recovery_task
    try:
        # First thing: every later await in this hook hands control back to the
        # loop, and any to_thread call made before the pool is resized queues
        # against the eight-thread default.
        configure_io_thread_pool()
        configure_creator_runtime_environment()
        data_root = require_creator_data_root()
        log_path = configure_creator_file_logging(data_root)
        mem_probe.start_probe(data_root)
        trace_event(
            "creator.runtime.starting",
            component="pawapp",
            attributes={
                "dataRoot": str(data_root),
                "logPath": str(log_path),
            },
        )
        dependency_status = await asyncio.to_thread(
            ensure_creator_runtime_dependencies,
        )
        await asyncio.to_thread(ensure_vendor_libs)
    except (CreatorDataRootError, CreatorBinaryDependencyError) as exc:
        trace_event(
            "creator.runtime.startup_failed",
            component="pawapp",
            status="error",
            attributes={
                "errorType": type(exc).__name__,
                "error": str(exc),
            },
        )
        logger.exception(
            "QwenPaw Creator runtime dependency preparation failed; startup aborted",
        )
        # 宿主 _fail_after_startup 会把 str(exc) 写进 record.diagnostics，
        # 在这里补上缺失依赖清单与修复指引，Apps 页才能直接可读。
        raise RuntimeError(_load_failure_message(exc)) from exc

    # 全量 Project/Review 恢复在慢存储上可能耗时数分钟，会顶穿宿主的
    # REGISTER_WALL_CLOCK_SECONDS 启动预算：超时即 CancelledError -> 插件被
    # marked FAILED -> 宿主 Unregistered all entries -> /version 变 404，部署
    # 的就绪轮询（一直等 200）随之失败。宿主只在本 hook 返回后才把插件置为
    # active，所以这里只保留“让 runtime 就位”的最小同步集，把恢复挪到 active
    # 之后的后台任务：/version 立即 200 通过就绪检查，恢复期间业务 API 经
    # project_file_services 门控返回 503，恢复完成后自动转 200。
    # Set the gate before scheduling: between create_task and the coroutine's
    # first scheduling the loop still serves requests, and an ungated business
    # request would run the minute-long create() synchronously in a threadpool
    # worker while racing the recovery for the registry lock.
    mark_runtime_preparing(True)
    _recovery_task = asyncio.create_task(
        _run_deferred_recovery(data_root, dependency_status),
    )
    logger.info(
        "QwenPaw Creator activated; project recovery deferred to background "
        "at %s",
        data_root,
    )

    # Loud, not silent: explicitly set review env vars take full control
    # and the settings-center toggles are ignored — a field incident had
    # review running with the UI switched off because a stale env stayed
    # injected in the launch command.
    from models.config import forced_review_env_overrides

    overrides = forced_review_env_overrides()
    if overrides:
        logger.warning(
            "Review tiers forced by environment (settings-center toggles "
            "are ignored for these): %s",
            ", ".join(f"{k}={v}" for k, v in overrides.items()),
        )
    logger.info(
        "QwenPaw Creator native tool status: %s",
        {
            name: {
                "status": item.status,
                "path": item.path,
                "source": item.source,
            }
            for name, item in dependency_status.items()
        },
    )
    configured = [
        key
        for key in (
            "TEXT_API_KEY",
            "VLM_API_KEY",
            "ASR_API_KEY",
            "TTS_API_KEY",
            "IMAGE_API_KEY",
            "VIDEO_API_KEY",
            "OSS_POLICY_API_KEY",
            "OSS_ACCESS_KEY_ID",
            "OSS_ENDPOINT",
        )
        if os.environ.get(key)
    ]
    if configured:
        logger.info(
            "QwenPaw Creator env-backed config available: %s",
            configured,
        )
    else:
        logger.warning(
            "QwenPaw Creator is installed, but no env-backed generation "
            "config was found. Configure creator_text_model, creator_vlm_model, creator_asr_model, "
            "creator_image_model, creator_video_model, and creator_media_oss "
            "in QwenPaw Tools, or set the matching TEXT/IMAGE/VIDEO/OSS "
            "environment variables.",
        )


async def _run_deferred_recovery(data_root: Path, dependency_status) -> None:
    """Converge on-disk Projects *after* the plugin is already active.

    Runs off the startup hook so a slow tree cannot blow the host startup
    budget.  While it runs, ``runtime_is_preparing()`` keeps business routes
    answering a retryable 503.  On failure the runtime is marked degraded
    (``mark_recovery_failed``) instead of tearing the plugin down, so
    ``/version`` stays 200 and the real cause surfaces on each business
    request as RUNTIME_RECOVERY_FAILED rather than a silent half-boot.
    """

    global _file_services, _maintenance_task
    mark_runtime_preparing(True)
    step_started = time.monotonic()

    def _step_done(name: str) -> None:
        """Log one recovery step's wall-clock cost and reset the stopwatch."""

        nonlocal step_started
        elapsed = time.monotonic() - step_started
        step_started = time.monotonic()
        logger.info("creator recovery step %s: %.1fs", name, elapsed)

    try:
        # Recovery scans every Project and takes minutes on a large tree.  The
        # event loop keeps answering while it runs; requests that arrive in
        # that window get a 503 instead of queueing behind the registry lock
        # the recovery holds.
        with preparing_file_services(data_root):
            services = await run_sync_io(creator_file_services, data_root)
            _step_done("file_services(recover+review+followup)")
            await run_sync_io(recover_interrupted_source_analysis, services)
            _step_done("source_analysis")
        reset_remote_ingest_admission()
        mem_probe.stage("runtime.prepared")
        await start_file_media_execution_services(services)
        _step_done("media_execution_services")
        await start_creator_agent_runtime(services)
        _step_done("agent_runtime")
        # Observation/read workers live only in process memory: fail their
        # orphaned QUEUED/RUNNING Tasks closed so waiters see a retryable
        # error instead of polling a record no worker will ever finish.
        await run_sync_io(
            recover_interrupted_source_observations,
            services,
        )
        _step_done("source_observations")
        await run_sync_io(
            recover_interrupted_source_video_reads,
            services,
        )
        _step_done("source_video_reads")
        await run_sync_io(recover_interrupted_source_memory, services)
        _step_done("source_memory_resume")
    except asyncio.CancelledError:
        # Shutdown raced the recovery.  preparing_file_services already dropped
        # any partial registration; re-raise so the task ends cancelled.
        mark_runtime_preparing(False)
        raise
    except BaseException as exc:  # noqa: BLE001
        mark_runtime_preparing(False)
        mark_recovery_failed(exc)
        trace_event(
            "creator.runtime.startup_failed",
            component="pawapp",
            status="error",
            attributes={
                "errorType": type(exc).__name__,
                "error": str(exc),
            },
        )
        logger.exception(
            "QwenPaw Creator deferred recovery failed; runtime degraded",
        )
        # 不 re-raise：插件保持 active，/version 继续 200；业务路由经
        # project_file_services 读到 recovery_failure() 后返回明确的
        # RUNTIME_RECOVERY_FAILED，而不是静默坏死。
        return

    _file_services = services
    mark_runtime_preparing(False)
    mark_recovery_failed(None)
    logger.info("QwenPaw Creator file runtime ready at %s", data_root)
    _maintenance_task = asyncio.create_task(_run_storage_maintenance(services))
    trace_event(
        "creator.runtime.started",
        component="pawapp",
        attributes={
            "dataRoot": str(data_root),
            "dependencyCount": len(dependency_status),
        },
    )
    project_errors = services.startup_recovery.integrity_errors
    review_errors = services.startup_review_recovery.integrity_errors
    if project_errors or review_errors:
        logger.error(
            "Creator startup recovery completed with %d Project and %d Review "
            "integrity error(s); affected Projects remain fail-closed",
            len(project_errors),
            len(review_errors),
        )


@app.hook("shutdown", priority=90)
async def _shutdown() -> None:
    global _file_services, _maintenance_task, _recovery_task
    trace_event(
        "creator.runtime.stopping",
        component="pawapp",
    )
    if _recovery_task is not None:
        # Recovery may still be converging Projects; cancel it before tearing
        # down the runtime it populates, or it would repopulate a half-stopped
        # registry.  preparing_file_services drops any partial registration.
        _recovery_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await _recovery_task
        _recovery_task = None
    services = _file_services
    _file_services = None
    if _maintenance_task is not None:
        # A sweep -- or a collapse child holding a rewritten session file --
        # must not outlive the app that owns the data root.  Cancelling the
        # task kills the child too; see _run_one.
        _maintenance_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await _maintenance_task
        _maintenance_task = None
    try:
        await drain_remote_ingest_tasks()
    finally:
        try:
            await drain_timeline_render_jobs()
        finally:
            try:
                await _shutdown_file_runtime(services)
            finally:
                mem_probe.stop_probe()


async def _shutdown_file_runtime(services: CreatorFileServices | None) -> None:
    """Stop the media/agent runtime layers in dependency order."""

    try:
        await _drain_source_media_services(services)
    finally:
        try:
            await shutdown_file_media_execution_services()
        finally:
            try:
                await shutdown_source_analysis_services()
            finally:
                try:
                    await stop_creator_agent_runtime()
                finally:
                    clear_creator_file_service_registry()
                    trace_event(
                        "creator.runtime.stopped",
                        component="pawapp",
                    )


async def _drain_source_media_services(  # pylint: disable=unused-argument
    services: CreatorFileServices | None,
) -> None:
    """Terminalize in-flight observation/read Tasks before shutdown."""

    try:
        await drain_source_observation_services()
    finally:
        try:
            await drain_source_video_reader_services()
        finally:
            pass


# The 'plugin' variable is what PluginLoader looks for.
plugin = app
