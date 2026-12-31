# -*- coding: utf-8 -*-
"""Plugin instance ledger, unload modes, and lifecycle facade."""

from __future__ import annotations

import asyncio
import inspect
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Literal

from ..memory.registry import memory_registry
from .activity import PluginActivity

logger = logging.getLogger(__name__)

# Generous until CloudPaw / other slow startups are calibrated. Only
# bounds ``await``; a synchronous ``requests.get`` still blocks the loop.
REGISTER_WALL_CLOCK_SECONDS = 300.0

# Last instance created for each id. Runtime hooks use this to attach
# diagnostics without holding a loader reference.
_LIVE_INSTANCES: dict[str, "PluginInstance"] = {}


def note_plugin_diagnostic(plugin_id: str, message: str) -> None:
    """Record a runtime diagnostic on the live instance, if any."""
    inst = _LIVE_INSTANCES.get(plugin_id)
    if inst is None:
        return
    inst.add_diagnostic(message)


class UnloadMode(str, Enum):
    """Three projections of the same teardown ledger."""

    SHUTDOWN = "shutdown"
    UNLOAD = "unload"
    UNINSTALL = "uninstall"


class PluginState(str, Enum):
    """Runtime state of one loaded (or failed) plugin instance."""

    ACTIVE = "active"
    FAILED = "failed"
    UNLOADING = "unloading"
    DISPOSED = "disposed"


class QuiescenceError(RuntimeError):
    """A hosted resource or channel did not stop."""

    def __init__(self, message: str, *, receipt: Any = None) -> None:
        super().__init__(message)
        self.receipt = receipt


@dataclass
class UnloadReceipt:
    """Reply from ``LifecycleDelegate.notify_unload``."""

    ok: bool = True
    detail: str = ""
    leftovers: list[str] = field(default_factory=list)


@dataclass
class UnloadReport:
    """Result of ``PluginInstance.dispose`` / ``PluginLifecycle.unload``."""

    plugin_id: str
    mode: UnloadMode
    clean: bool = True
    errors: list[str] = field(default_factory=list)
    leftovers: list[str] = field(default_factory=list)
    workspace_leaks: list[str] = field(default_factory=list)
    receipt: UnloadReceipt | None = None
    quiescent: bool = True
    needs_restart: bool = False
    failed_shutdown_hooks: list[str] = field(default_factory=list)
    failed_channel_stops: list[str] = field(default_factory=list)

    def absorb(self, other: "UnloadReport") -> None:
        """Merge errors and flags from another report into this one."""
        if not other.clean:
            self.clean = False
        if not other.quiescent:
            self.quiescent = False
        if other.needs_restart:
            self.needs_restart = True
        self.errors.extend(other.errors)
        self.failed_shutdown_hooks.extend(other.failed_shutdown_hooks)
        self.failed_channel_stops.extend(other.failed_channel_stops)
        self.leftovers.extend(other.leftovers)
        self.workspace_leaks.extend(other.workspace_leaks)
        if other.receipt is not None:
            self.receipt = other.receipt


@dataclass
class ReloadReport:
    """Result of ``PluginLifecycle.reload``."""

    plugin_id: str
    ok: bool = True
    unchanged: bool = False
    errors: list[str] = field(default_factory=list)
    generation: int = 0
    needs_restart: bool = False
    rolled_back: bool = False


class PluginReloadError(RuntimeError):
    """A failed reinstall with the actual outcome of runtime recovery."""

    def __init__(self, report: ReloadReport, effective_version: str | None):
        self.report = report
        self.effective_version = effective_version
        message = (
            f"; ".join(report.errors)
            or f"Reload of '{report.plugin_id}' failed"
        )
        super().__init__(message)


class _ShutdownChannels:
    """Pause one unload after its hooks, inside its lifecycle reservation."""

    def __init__(self):
        self.hooks_done = asyncio.Event()
        self.result = asyncio.get_running_loop().create_future()

    async def wait(self, report: UnloadReport) -> None:
        self.hooks_done.set()
        failure = await self.result
        if failure is not None:
            report.absorb(failure)


@dataclass
class ConfigUpdateReport:
    """Result of ``PluginLifecycle.update_config``."""

    plugin_id: str
    ok: bool = True
    unchanged: bool = False
    errors: list[str] = field(default_factory=list)
    requires_confirmation: bool = False
    conflict: bool = False
    legacy_hooks: list[str] = field(default_factory=list)
    needs_restart: bool = False
    quiescent: bool = True


@dataclass
class LedgerEntry:
    """One recorded registration and how to undo it."""

    desc: str
    teardown: Callable[..., Any] | None
    layer: Literal["runtime", "install"]
    shutdown_critical: bool = True
    kind: str = "official"


class LifecycleDelegate:
    """Single predicate for the five reserved branch points.

    Default implementation equals today's in-process, shared-site behaviour.
    Isolation fills these in later; callers only ask the delegate.
    """

    def owns_commit(self, plugin_id: str) -> bool:
        del plugin_id
        return True

    def owns_dependency_env(self, plugin_id: str) -> bool:
        del plugin_id
        return True

    async def notify_unload(
        self,
        plugin_id: str,
        mode: UnloadMode,
    ) -> UnloadReceipt:
        del plugin_id, mode
        return UnloadReceipt(ok=True, detail="local")


class PluginInstance:
    """One loaded plugin: state, generation, two-layer ledger."""

    def __init__(self, plugin_id: str, *, generation: int = 0) -> None:
        self.plugin_id = plugin_id
        self.activity = PluginActivity(plugin_id)
        self.delegate: LifecycleDelegate | None = None
        self.state = PluginState.ACTIVE
        self.generation = generation
        self.activated = False
        self.diagnostics: list[str] = []
        self.source_path: Any = None
        self.config: dict[str, Any] = {}
        self.activation_tool_configs: dict[
            str,
            dict[str, dict[str, Any] | None],
        ] = {}
        self.accepts_provision_declarations = False
        self.pending_provisions: list[Callable[[], Awaitable[None]]] = []
        self._runtime: list[LedgerEntry] = []
        self._install: list[LedgerEntry] = []
        self._created_dests: list[str] = []
        self._txn_escapes: list[tuple[str, Any]] = []
        self._dispose_task: asyncio.Task[UnloadReport] | None = None
        _LIVE_INSTANCES[plugin_id] = self

    def note_created_dest(self, dest: str) -> None:
        """Record a destination created during this load transaction."""
        if self.activated:
            return
        if dest and dest not in self._created_dests:
            self._created_dests.append(dest)

    def created_dests(self) -> list[str]:
        return list(self._created_dests)

    def clear_created_dests(self) -> None:
        """Drop this-txn create list after the load transaction commits."""
        self._created_dests.clear()

    def note_txn_escape(self, desc: str, teardown: Any) -> None:
        """Record a this-txn escape row.

        ``teardown`` is the this-txn undo only when ``setup`` actually
        ran. Pass ``None`` to drop a newly written inventory row without
        calling the author's uninstall teardown.
        """
        if self.activated:
            return
        if desc:
            self._txn_escapes.append((desc, teardown))

    def txn_escapes(self) -> list[tuple[str, Any]]:
        return list(self._txn_escapes)

    def clear_txn_escapes(self) -> None:
        """Drop this-txn escape list after commit or after undo."""
        self._txn_escapes.clear()

    def retain_txn_escapes(self, descs: list[str]) -> None:
        """Keep only unfinished cleanup handles after a partial rollback."""
        self._txn_escapes[:] = [
            row for row in self._txn_escapes if row[0] in descs
        ]

    def legacy_uninstall_descs(self) -> list[str]:
        """Return runtime rows recorded as legacy uninstall hooks."""
        return [
            entry.desc
            for entry in self._runtime
            if entry.kind == "legacy_uninstall"
        ]

    def has_runtime_ledger(self) -> bool:
        """Whether the runtime teardown ledger still has rows."""
        return bool(self._runtime)

    def refuse_unquiescent_reregister(self) -> None:
        """Refuse ``register()`` while a FAILED instance still has handles."""
        if self.state is PluginState.FAILED and self.has_runtime_ledger():
            raise RuntimeError(
                f"Plugin '{self.plugin_id}' is FAILED and not quiescent; "
                "new register() is forbidden",
            )

    def guard_register(self) -> None:
        """Refuse new long-lived registrations while unloading or disposed."""
        if self.state in {PluginState.UNLOADING, PluginState.DISPOSED}:
            raise RuntimeError(
                f"Plugin '{self.plugin_id}' is {self.state.value}; "
                "new registrations are forbidden",
            )

    def record_runtime(
        self,
        desc: str,
        teardown: Callable[..., Any] | None = None,
        *,
        shutdown_critical: bool = True,
        kind: str = "official",
    ) -> None:
        self.guard_register()
        self._runtime.append(
            LedgerEntry(
                desc=desc,
                teardown=teardown,
                layer="runtime",
                shutdown_critical=shutdown_critical,
                kind=kind,
            ),
        )

    def record_install(
        self,
        desc: str,
        teardown: Callable[..., Any] | None = None,
        *,
        kind: str = "provision",
    ) -> None:
        self.guard_register()
        self._install.append(
            LedgerEntry(
                desc=desc,
                teardown=teardown,
                layer="install",
                shutdown_critical=False,
                kind=kind,
            ),
        )

    def owns_commit(self) -> bool:
        """Whether provision / directory swap belong to this process."""
        if self.delegate is None:
            return True
        return self.delegate.owns_commit(self.plugin_id)

    def mark_failed(self, reason: str) -> None:
        if self.state is PluginState.DISPOSED:
            if reason and reason not in self.diagnostics:
                self.diagnostics.append(reason)
            return
        self.state = PluginState.FAILED
        if reason and reason not in self.diagnostics:
            self.diagnostics.append(reason)

    def add_diagnostic(self, message: str) -> None:
        if message and message not in self.diagnostics:
            self.diagnostics.append(message)

    async def teardown_runtime(self) -> UnloadReport:
        """Undo runtime ledger rows; keep modules and this instance.

        Does not run the install layer, does not mark the instance
        disposed, and does not touch ``sys.modules``. Rows stay on
        the ledger until every teardown succeeds so a later retry
        can stop leftover handles.
        """
        report = UnloadReport(
            plugin_id=self.plugin_id,
            mode=UnloadMode.UNLOAD,
        )
        previous = self.state
        self.activated = False
        self.state = PluginState.UNLOADING
        entries = list(self._runtime)
        interrupted = False
        try:
            for entry in reversed(entries):
                if entry.teardown is None:
                    continue
                try:
                    result = entry.teardown()
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:  # noqa: BLE001
                    _record_teardown_failure(report, entry, exc)
        except BaseException:
            interrupted = True
            report.clean = False
            report.quiescent = False
            report.needs_restart = True
            raise
        finally:
            if interrupted or not report.quiescent:
                self.state = PluginState.FAILED
            else:
                self._runtime.clear()
                if previous is PluginState.FAILED:
                    self.state = PluginState.FAILED
                else:
                    self.state = PluginState.ACTIVE
            self._dispose_task = None
        return report

    async def dispose(
        self,
        mode: UnloadMode,
        *,
        before_install: Callable[[], Awaitable[None]] | None = None,
    ) -> UnloadReport:
        """Run the ledger for *mode*. Waitable and idempotent."""
        if (
            self._dispose_task is not None
            and not self._dispose_task.done()
            and self.state is PluginState.UNLOADING
        ):
            return await self._dispose_task
        if self.state is PluginState.DISPOSED:
            return UnloadReport(
                plugin_id=self.plugin_id,
                mode=mode,
                clean=True,
            )
        loop = asyncio.get_running_loop()
        self._dispose_task = loop.create_task(
            self._dispose_body(mode, before_install),
        )
        try:
            return await self._dispose_task
        except asyncio.CancelledError:
            if not self._dispose_task.done():
                self._dispose_task.cancel()
                try:
                    await self._dispose_task
                except asyncio.CancelledError:
                    pass
            raise

    async def _dispose_body(
        self,
        mode: UnloadMode,
        before_install: Callable[[], Awaitable[None]] | None = None,
    ) -> UnloadReport:
        self.state = PluginState.UNLOADING
        self.activated = False
        report = UnloadReport(plugin_id=self.plugin_id, mode=mode)
        interrupted = False
        try:
            # The install layer can delete files needed by live resources.
            # It must not run until every runtime teardown proves quiescence.
            entries = _runtime_entries_for_mode(self._runtime, mode)
            await _run_ledger_teardowns(entries, report)
            if mode is UnloadMode.UNINSTALL and report.quiescent:
                if before_install is not None:
                    try:
                        await before_install()
                    except Exception as exc:  # noqa: BLE001
                        report.clean = False
                        report.errors.append(
                            f"persisted config cleanup: {exc}",
                        )
                        return report
                await _run_ledger_teardowns(list(self._install), report)
        except BaseException:
            interrupted = True
            report.clean = False
            report.quiescent = False
            report.needs_restart = True
            raise
        finally:
            if interrupted or not report.clean:
                self.state = PluginState.FAILED
            else:
                self.state = PluginState.DISPOSED
        return report


async def _run_ledger_teardowns(
    entries: list[LedgerEntry],
    report: UnloadReport,
) -> None:
    """Run one ledger layer in serial LIFO order, collecting failures."""
    for entry in reversed(entries):
        if entry.teardown is None:
            continue
        try:
            result = entry.teardown()
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001
            _record_teardown_failure(report, entry, exc)


def _record_teardown_failure(
    report: UnloadReport,
    entry: "LedgerEntry",
    exc: BaseException,
) -> None:
    """Mark *report* from a teardown exception.

    A teardown that raises has not proved the resource stopped. Fail
    closed: do not treat ordinary ``Exception`` as quiescent.
    """
    report.clean = False
    report.errors.append(f"{entry.desc}: {exc}")
    report.quiescent = False
    report.needs_restart = True
    receipt = getattr(exc, "receipt", None)
    if receipt is not None:
        report.receipt = UnloadReceipt(
            ok=False,
            detail=str(exc),
            leftovers=[str(receipt)],
        )
    logger.error(
        "Teardown '%s' did not go quiescent for plugin '%s': %s",
        entry.desc,
        report.plugin_id,
        exc,
        exc_info=True,
    )


def _runtime_entries_for_mode(
    runtime: list[LedgerEntry],
    mode: UnloadMode,
) -> list[LedgerEntry]:
    """Select runtime entries; install cleanup has a separate barrier."""
    selected: list[LedgerEntry] = []
    if mode is UnloadMode.SHUTDOWN:
        # Hosted resources only. Table / intent / hook-row teardowns
        # are skipped; author shutdown callbacks run separately.
        selected.extend(
            e
            for e in runtime
            if e.shutdown_critical and e.kind in {"custody", "effect"}
        )
        return selected
    # unload / uninstall: all runtime, including shutdown_critical=False
    selected.extend(runtime)
    return selected


class PluginLifecycle:
    """Facade for load / unload / reload / update_config."""

    def __init__(self, loader: Any) -> None:
        self._loader = loader
        self.delegate = LifecycleDelegate()
        self._instances: dict[str, PluginInstance] = {}
        self._activities: dict[str, PluginActivity] = {}

    def activity(self, plugin_id: str) -> PluginActivity:
        """One admission gate across all generations of a plugin."""
        if plugin_id not in self._activities:
            self._activities[plugin_id] = PluginActivity(plugin_id)
        return self._activities[plugin_id]

    async def prepare_backend(
        self,
        binding,
        *,
        allow_install,
        probe,
        wheels=(),
        owns_dependency_env=True,
    ):
        """Enforce dependency ownership for preparation and probes."""
        owns_dependency_env = (
            self.delegate.owns_dependency_env(
                binding.description.manifest.id,
            )
            and owns_dependency_env
        )
        return await binding.prepare(
            allow_install=allow_install and owns_dependency_env,
            probe=probe,
            wheels=wheels if owns_dependency_env else (),
            owns_dependency_env=owns_dependency_env,
        )

    async def preflight_backend(
        self,
        binding,
        *,
        allow_install,
        probe,
        **kwargs,
    ):
        """Check execution eligibility before destructive lifecycle changes."""
        await self._loader._prepare_registration_dependencies(
            binding,
            allow_install and kwargs.get("owns_dependency_env", True),
        )
        async with self._loader._dependency_registration(
            binding,
            attach=False,
        ) as token:
            snapshot = await self.prepare_backend(
                binding,
                allow_install=allow_install,
                probe=probe,
                **kwargs,
            )
            return await self._loader._admit_dependencies(
                binding,
                token,
                snapshot,
            )

    def get_instance(self, plugin_id: str) -> PluginInstance | None:
        return self._instances.get(plugin_id)

    def ensure_instance(
        self,
        plugin_id: str,
        *,
        generation: int | None = None,
    ) -> PluginInstance:
        inst = self._instances.get(plugin_id)
        if inst is None or inst.state is PluginState.DISPOSED:
            if inst is not None:
                self.drop_instance(plugin_id)
            inst = PluginInstance(
                plugin_id,
                generation=0 if generation is None else generation,
            )
            self._instances[plugin_id] = inst
            inst.delegate = self.delegate
            inst.activity = self.activity(plugin_id)
            return inst
        if generation is not None and inst.generation != generation:
            raise RuntimeError(
                f"Plugin '{plugin_id}' instance generation "
                f"{inst.generation} cannot be reused as {generation}",
            )
        inst.delegate = self.delegate
        inst.activity = self.activity(plugin_id)
        return inst

    def drop_instance(self, plugin_id: str) -> None:
        dropped = self._instances.pop(plugin_id, None)
        if _LIVE_INSTANCES.get(plugin_id) is dropped:
            _LIVE_INSTANCES.pop(plugin_id, None)

    async def load(
        self,
        manifest: Any,
        source_path: Any,
        config: dict[str, Any] | None = None,
        *,
        allow_install: bool = False,
        activate: bool = True,
    ) -> Any:
        """Load one plugin under the loader lock.

        Defaults to activating (project + start) before success.
        Boot two-phase load must pass ``activate=False``.
        """
        return await self._loader.load_plugin(
            manifest,
            source_path,
            config,
            allow_install=allow_install,
            activate=activate,
        )

    async def activate(
        self,
        plugin_id: str,
        *,
        startup_mode: str = f"transactional",
    ) -> None:
        """Activate one registered plugin under the loader lock.

        The lock lives here; ``PluginLoader.activate_plugin_unlocked``
        is the only commit implementation.
        """
        async with self._loader.plugin_lifecycle(plugin_id):
            await self._loader.activate_plugin_unlocked(
                plugin_id,
                startup_mode=startup_mode,
            )

    async def unload(
        self,
        plugin_id: str,
        mode: UnloadMode,
        *,
        delete_files: bool = False,
        interrupt_tasks: bool = False,
    ) -> UnloadReport:
        """Unload one plugin. ``delete_files`` only applies to uninstall."""
        async with self._loader.plugin_lifecycle(plugin_id):
            return await self._unload_unlocked(
                plugin_id,
                mode,
                delete_files=delete_files,
                interrupt_tasks=interrupt_tasks,
            )

    async def _unload_unlocked(
        self,
        plugin_id: str,
        mode: UnloadMode,
        *,
        delete_files: bool,
        interrupt_tasks: bool = False,
        shutdown_channels: _ShutdownChannels | None = None,
    ) -> UnloadReport:
        if not self.delegate.owns_commit(plugin_id):
            receipt = await self.delegate.notify_unload(plugin_id, mode)
            report = UnloadReport(
                plugin_id=plugin_id,
                mode=mode,
                clean=receipt.ok,
                leftovers=list(receipt.leftovers),
                receipt=receipt,
            )
            return report

        inst = self._instances.get(plugin_id)
        if inst is None:
            inst = PluginInstance(plugin_id)
            self._instances[plugin_id] = inst

        if mode is UnloadMode.UNINSTALL:
            delete_files = True
        elif mode is UnloadMode.SHUTDOWN:
            delete_files = False

        report = await self._loader.unload_plugin_with_mode(
            plugin_id,
            mode,
            instance=inst,
            delete_files=delete_files,
            interrupt_tasks=interrupt_tasks,
            shutdown_channels=shutdown_channels,
        )
        if (
            mode is not UnloadMode.SHUTDOWN
            and report.quiescent
            and self._loader.get_loaded_plugin(plugin_id) is None
        ):
            self.drop_instance(plugin_id)
        return report

    async def reload(
        self,
        plugin_id: str,
        new_source: Any = None,
        config: dict[str, Any] | None = None,
        *,
        allow_install: bool = False,
        interrupt_tasks: bool = False,
    ) -> ReloadReport:
        """Replace plugin code: probe first, then unload, then load."""
        async with self._loader.plugin_lifecycle(plugin_id):
            if not self.delegate.owns_commit(plugin_id):
                return ReloadReport(
                    plugin_id=plugin_id,
                    ok=False,
                    unchanged=True,
                    errors=["commit is not owned by this process"],
                )
            return await self._loader.reload_plugin_unlocked(
                plugin_id,
                new_source=new_source,
                config=config,
                allow_install=allow_install,
                interrupt_tasks=interrupt_tasks,
                owns_dependency_env=self.delegate.owns_dependency_env(
                    plugin_id,
                ),
            )

    async def update_config(
        self,
        plugin_id: str,
        new_config: dict[str, Any]
        | Callable[[dict[str, Any]], dict[str, Any]],
        *,
        confirm_legacy: bool = False,
        interrupt_tasks: bool = False,
    ) -> ConfigUpdateReport:
        """Rebuild contributions from *new_config* without reimporting."""
        async with self._loader.plugin_lifecycle(plugin_id):
            if callable(new_config):
                from copy import deepcopy

                instance = self.get_instance(plugin_id)
                new_config = new_config(
                    deepcopy(instance.config or {}) if instance else {},
                )
            async with self.activity(plugin_id).mutation(
                interrupt_tasks=interrupt_tasks,
            ):
                try:
                    return await self._update_config_unlocked(
                        plugin_id,
                        new_config,
                        confirm_legacy=confirm_legacy,
                    )
                finally:
                    memory_registry.cancel_owner_unload(plugin_id)

    async def _update_config_unlocked(
        self,
        plugin_id: str,
        new_config: dict[str, Any],
        *,
        confirm_legacy: bool,
    ) -> ConfigUpdateReport:
        """Keep temporary admissions owned through switch and recovery."""
        admissions = AsyncExitStack()
        try:
            return await self._update_config_transaction(
                plugin_id,
                new_config,
                confirm_legacy=confirm_legacy,
                admissions=admissions,
            )
        finally:
            await admissions.aclose()

    # pylint: disable=too-many-return-statements,too-many-statements
    # pylint: disable=too-many-branches
    # Lifecycle and Loader share the same locked transaction boundaries.
    # pylint: disable=protected-access
    async def _update_config_transaction(
        self,
        plugin_id: str,
        new_config: dict[str, Any],
        *,
        confirm_legacy: bool,
        admissions,
    ) -> ConfigUpdateReport:
        from .settings import persist_plugin_settings, runtime_config
        from .execution_backend import probes_before_activation
        from .loader import _DependencyAdmission

        if not isinstance(new_config, dict):
            return ConfigUpdateReport(
                plugin_id=plugin_id,
                ok=False,
                unchanged=True,
                errors=["config must be an object"],
            )
        inst = self._instances.get(plugin_id)
        record = self._loader.get_loaded_plugin(plugin_id)
        previous_diagnostics = list(record.diagnostics) if record else []
        if record is not None:
            try:
                binding = await self._loader._binding_for_record(record)
                validate = getattr(
                    binding.backend,
                    "validate_config_update",
                    None,
                )
                if validate is not None:
                    validate(binding.description, new_config)
            except Exception as exc:
                return ConfigUpdateReport(
                    plugin_id=plugin_id,
                    ok=False,
                    unchanged=True,
                    errors=[str(exc)],
                )
        if inst is None or record is None or record.instance is None:
            return ConfigUpdateReport(
                plugin_id=plugin_id,
                ok=False,
                unchanged=True,
                errors=[f"Plugin '{plugin_id}' is not loaded"],
            )
        legacy = inst.legacy_uninstall_descs()
        if legacy and not confirm_legacy:
            return ConfigUpdateReport(
                plugin_id=plugin_id,
                ok=False,
                unchanged=True,
                requires_confirmation=True,
                legacy_hooks=legacy,
                errors=[
                    "plugin uses a legacy uninstall hook; "
                    "confirm to continue",
                ],
            )
        from .registry import MemoryBackendInUseError

        try:
            self._loader.registry.assert_memory_backends_not_in_use(plugin_id)
        except MemoryBackendInUseError as exc:
            return ConfigUpdateReport(
                plugin_id=plugin_id,
                ok=False,
                unchanged=True,
                conflict=True,
                errors=[str(exc)],
            )
        incoming = runtime_config(new_config)
        previous = dict(inst.config or {})
        previous_state = inst.state
        previous_status = record.status
        previous_enabled = record.enabled
        previous_global_enabled = record.global_enabled
        previous_definition = record.instance
        from ..utils.io_utils import run_sync_io

        candidate_admission = None
        old_admission = None
        try:
            if (
                record.global_enabled
                if record.global_enabled is not None
                else record.enabled
            ):
                candidate_admission = _DependencyAdmission(binding)
                candidate_token = await admissions.enter_async_context(
                    self._loader._dependency_registration(
                        binding,
                        admission=candidate_admission,
                        attach=False,
                    ),
                )
                await self._loader._observe_host_dependencies(
                    binding,
                    candidate_token,
                )
                snapshot = await self.prepare_backend(
                    binding,
                    allow_install=False,
                    probe=probes_before_activation(binding),
                )
                candidate_admission.snapshot = (
                    await self._loader._admit_dependencies(
                        binding,
                        candidate_token,
                        snapshot,
                    )
                )
                # Candidate cleanup must not withdraw recovery's evidence.
                old_admission = _DependencyAdmission(binding)
                old_token = await admissions.enter_async_context(
                    self._loader._dependency_registration(
                        binding,
                        admission=old_admission,
                        attach=False,
                    ),
                )
                await self._loader._observe_host_dependencies(
                    binding,
                    old_token,
                )
                old_admission.snapshot = (
                    await self._loader._admit_dependencies(
                        binding,
                        old_token,
                        candidate_admission.snapshot,
                    )
                )
        except Exception as exc:
            return ConfigUpdateReport(
                plugin_id=plugin_id,
                ok=False,
                unchanged=True,
                needs_restart=bool(
                    getattr(exc, "needs_restart", False)
                    or getattr(
                        getattr(exc, "decision", None),
                        "require_restart",
                        False,
                    ),
                ),
                errors=[str(exc)],
            )

        persisted = False

        def persist_incoming() -> None:
            nonlocal persisted
            persist_plugin_settings(plugin_id, config=incoming)
            # run_sync_io waits for the worker even when cancelled. Record
            # its outcome so cancellation cannot undo a completed disk commit.
            persisted = True

        teardown_report = await self._loader.teardown_config_runtime(
            plugin_id,
            inst,
        )
        if not teardown_report.quiescent:
            record.status = "failed"
            record.diagnostics = list(inst.diagnostics)
            return ConfigUpdateReport(
                plugin_id=plugin_id,
                ok=False,
                needs_restart=True,
                quiescent=False,
                errors=list(teardown_report.errors)
                or ["hosted resources did not go quiescent"],
            )
        pending_batch = None
        try:
            self._loader.registry.unregister_plugin(plugin_id)
            await self._loader.reregister_unlocked(
                plugin_id,
                incoming,
                dependency_admission=candidate_admission,
            )
            pending_batch = await self._loader.activate_plugin_unlocked(
                plugin_id,
                preserve_instance_on_failure=True,
                defer_channel_activate=True,
            )
            if pending_batch is not None:
                pending_batch.verify()
            await run_sync_io(persist_incoming)
            inst.config = incoming
            await self._loader.release_prepared_channels(
                pending_batch,
                plugin_id=plugin_id,
            )
        except BaseException as exc:
            if persisted:
                inst.config = incoming
                if pending_batch is not None:
                    await self._loader.release_prepared_channels(
                        pending_batch,
                        plugin_id=plugin_id,
                    )
                raise
            undo_report = getattr(exc, "plugin_cleanup_report", None)
            if undo_report is None:
                undo_report = await self._loader.teardown_config_runtime(
                    plugin_id,
                    inst,
                )
            if not undo_report.quiescent:
                inst.mark_failed(
                    str(exc) or "config update did not go quiescent",
                )
                record.status = "failed"
                record.diagnostics = list(inst.diagnostics)
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return ConfigUpdateReport(
                    plugin_id=plugin_id,
                    ok=False,
                    needs_restart=True,
                    quiescent=False,
                    errors=[str(exc)]
                    + list(
                        undo_report.errors
                        or ["hosted resources did not go quiescent"],
                    ),
                )
            restore_error = ""
            restore_cleanup: UnloadReport | None = None
            try:
                self._loader.registry.unregister_plugin(plugin_id)
                record.instance = previous_definition
                record.enabled = previous_enabled
                record.global_enabled = previous_global_enabled
                await self._loader.reregister_unlocked(
                    plugin_id,
                    previous,
                    dependency_admission=old_admission,
                )
                await self._loader.activate_plugin_unlocked(
                    plugin_id,
                    preserve_instance_on_failure=True,
                    startup_mode=f"restore",
                )
                inst.config = previous
                inst.state = previous_state
                record.status = previous_status
                record.enabled = previous_enabled
                record.global_enabled = previous_global_enabled
                record.diagnostics = previous_diagnostics
            except BaseException as restore_exc:
                restore_cleanup = getattr(
                    restore_exc,
                    "plugin_cleanup_report",
                    None,
                )
                inst.mark_failed(str(restore_exc) or "config restore failed")
                record.status = "failed"
                record.diagnostics = list(inst.diagnostics)
                restore_error = str(restore_exc) or type(restore_exc).__name__
                logger.exception(
                    "Failed to restore config for plugin '%s'",
                    plugin_id,
                )
                if isinstance(restore_exc, asyncio.CancelledError):
                    raise
            if isinstance(exc, asyncio.CancelledError):
                raise
            errors = [str(exc)]
            if restore_error:
                errors.append(f"restore failed: {restore_error}")
            if restore_cleanup is not None:
                errors.extend(restore_cleanup.errors)
            return ConfigUpdateReport(
                plugin_id=plugin_id,
                ok=False,
                needs_restart=bool(restore_error),
                quiescent=(
                    restore_cleanup.quiescent
                    if restore_cleanup is not None
                    else True
                ),
                errors=errors,
            )
        return ConfigUpdateReport(plugin_id=plugin_id, ok=True)

    # Lifecycle and Loader share the locked load boundary.
    # pylint: disable=protected-access
    async def set_enabled(
        self,
        plugin_id: str,
        enabled: bool,
        *,
        interrupt_tasks: bool = False,
    ) -> Any:
        """Persist an enable only after the bound definition activates."""
        from .settings import (
            persist_plugin_settings,
            runtime_config,
            clear_plugin_intent,
        )
        from .execution_backend import probes_before_activation
        from ..config.utils import load_config
        from ..utils.io_utils import run_sync_io

        async with self._loader.plugin_lifecycle(plugin_id):
            record = self._loader.get_loaded_plugin(plugin_id)
            if not enabled:
                if record is not None:
                    report = await self._unload_unlocked(
                        plugin_id,
                        UnloadMode.UNLOAD,
                        delete_files=False,
                        interrupt_tasks=interrupt_tasks,
                    )
                    if not report.quiescent:
                        return report
                else:
                    report = None
                await run_sync_io(
                    persist_plugin_settings,
                    plugin_id,
                    enabled=False,
                )
                return report
            if (
                record is not None
                and record.enabled
                and record.status == "active"
            ):
                await run_sync_io(
                    persist_plugin_settings,
                    plugin_id,
                    enabled=True,
                )
                await run_sync_io(
                    clear_plugin_intent,
                    plugin_id,
                    plugins_dir=self._loader.plugin_dirs[0],
                )
                self._loader.startup_blocked_plugins.discard(plugin_id)
                return record
            await self._loader._retry_plugin_recovery_unlocked(plugin_id)
            record = self._loader.get_loaded_plugin(plugin_id)
            source = (
                record.source_path
                if record is not None
                else self._loader.find_installed_plugin_dir(plugin_id)
            )
            if source is None:
                raise KeyError(f"Plugin '{plugin_id}' is not installed")
            if record is not None:
                binding = await self._loader._binding_for_record(record)
                manifest = binding.description.manifest
            else:
                _, manifest = await run_sync_io(
                    self._loader._read_source_manifest,
                    source,
                )
                binding = await run_sync_io(
                    self._loader.backend_resolver.resolve,
                    source,
                    manifest,
                )
            inst = self._instances.get(plugin_id)
            config = (
                dict(inst.config or {})
                if inst is not None
                else runtime_config(
                    (load_config().plugins or {}).get(plugin_id),
                )
            )
            await self.preflight_backend(
                binding,
                allow_install=False,
                probe=probes_before_activation(binding),
            )
            await binding.backend.before_activate(binding.description)
            if record is not None:
                report = await self._unload_unlocked(
                    plugin_id,
                    UnloadMode.UNLOAD,
                    delete_files=False,
                    interrupt_tasks=interrupt_tasks,
                )
                if not report.quiescent:
                    return report
            blocked = plugin_id in self._loader.startup_blocked_plugins
            self._loader.startup_blocked_plugins.discard(plugin_id)
            pending_batch = None
            persisted = False
            try:
                record = await self._loader._load_plugin_unlocked(
                    manifest,
                    source,
                    {**config, "enabled": True},
                    activate=False,
                    backend_binding=binding,
                    prepared=True,
                )
                if record.status == f"registered" and record.enabled:
                    pending_batch = (
                        await self._loader.activate_plugin_unlocked(
                            plugin_id,
                            defer_channel_activate=True,
                        )
                    )
                    if pending_batch is not None:
                        pending_batch.verify()

                    def persist_enabled():
                        nonlocal persisted
                        persist_plugin_settings(plugin_id, enabled=True)
                        persisted = True

                    await run_sync_io(persist_enabled)
                    await run_sync_io(
                        clear_plugin_intent,
                        plugin_id,
                        plugins_dir=self._loader.plugin_dirs[0],
                    )
                    await self._loader.release_prepared_channels(
                        pending_batch,
                        plugin_id=plugin_id,
                    )
                elif blocked:
                    self._loader.startup_blocked_plugins.add(plugin_id)
                return record
            except BaseException:
                if persisted:
                    if pending_batch is not None:
                        await self._loader.release_prepared_channels(
                            pending_batch,
                            plugin_id=plugin_id,
                        )
                    raise
                if plugin_id in self._loader._loaded_plugins:
                    await self._unload_unlocked(
                        plugin_id,
                        UnloadMode.UNLOAD,
                        delete_files=False,
                        interrupt_tasks=interrupt_tasks,
                    )
                if blocked:
                    self._loader.startup_blocked_plugins.add(plugin_id)
                raise

    async def stop_channels_for_teardown(self, leases, mode):
        """Drain channels for shutdown or retire crashed ones at uninstall."""
        from ..app.channels.isolated_proxy import IsolatedChannelProxy
        from ..app.channels.manager import ChannelHandle

        owners = self._loader.registry.runtime_owners
        stops = {}
        for lease in leases:
            if lease.key.kind != "channel" or not self.delegate.owns_commit(
                lease.plugin_id,
            ):
                continue
            channel = owners.resource(lease)
            handle = getattr(channel, "_manager_handle", None)
            if (
                not isinstance(handle, ChannelHandle)
                or handle.channel is not channel
            ):
                continue
            if mode is UnloadMode.UNINSTALL and not (
                isinstance(channel, IsolatedChannelProxy)
                and channel.channel_process.exited_before_stop
            ):
                continue
            stops[lease] = handle.manager.stop_one(
                handle.key,
                expected=handle,
                retire_reaped=True,
            )

        results = await asyncio.gather(*stops.values(), return_exceptions=True)
        failures = {}
        for lease, result in zip(stops, results):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, Exception):
                detail = str(result)
            elif not result.stopped and not (
                mode is UnloadMode.UNINSTALL and result.recovered_crash
            ):
                detail = result.detail
            else:
                continue
            report = failures.setdefault(
                lease.plugin_id,
                UnloadReport(lease.plugin_id, mode),
            )
            report.clean = False
            error = f"{lease.key.name}: {detail}"
            report.errors.append(error)
            if lease in owners.leases(lease.plugin_id):
                report.quiescent = False
                report.needs_restart = True
            elif isinstance(result, Exception) or not result.recovered_crash:
                report.failed_channel_stops.append(error)
        return failures

    async def unload_all(self, mode: UnloadMode) -> list[UnloadReport]:
        """Unload every known instance (used at process shutdown)."""
        leases = self._loader.registry.runtime_owners.leases()
        plugin_ids = dict.fromkeys(
            (*self._instances, *(lease.plugin_id for lease in leases)),
        )

        async def unload_one(plugin_id, channels=None):
            try:
                if channels is None:
                    return await self.unload(plugin_id, mode)
                async with self._loader.plugin_lifecycle(plugin_id):
                    return await self._unload_unlocked(
                        plugin_id,
                        mode,
                        delete_files=False,
                        shutdown_channels=channels,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Failed to %s plugin '%s': %s",
                    mode.value,
                    plugin_id,
                    exc,
                    exc_info=True,
                )
                return UnloadReport(
                    plugin_id=plugin_id,
                    mode=mode,
                    clean=False,
                    quiescent=False,
                    needs_restart=True,
                    errors=[str(exc)],
                )
            finally:
                # Preparation can fail before the channel stop stage.
                if channels is not None:
                    channels.hooks_done.set()

        if mode is not UnloadMode.SHUTDOWN or not any(
            lease.key.kind == "channel" for lease in leases
        ):
            return [await unload_one(plugin_id) for plugin_id in plugin_ids]

        completed = {}
        paused = {}
        async with asyncio.TaskGroup() as group:
            for plugin_id in plugin_ids:
                channels = _ShutdownChannels()
                task = group.create_task(unload_one(plugin_id, channels))
                await channels.hooks_done.wait()
                if task.done():
                    completed[plugin_id] = task.result()
                else:
                    paused[plugin_id] = (task, channels)

            if paused:
                owners = self._loader.registry.runtime_owners
                failures = await self.stop_channels_for_teardown(
                    (
                        lease
                        for lease in owners.leases()
                        if lease.plugin_id in paused
                    ),
                    mode,
                )
                # Resume ledger teardown in order; only worker stops overlap.
                for plugin_id, (task, channels) in paused.items():
                    if not channels.result.done():
                        channels.result.set_result(failures.get(plugin_id))
                    completed[plugin_id] = await task
        return [completed[plugin_id] for plugin_id in plugin_ids]


async def await_with_budget(
    result: Any,
    *,
    seconds: float,
    what: str,
    plugin_id: str,
) -> Any:
    """Await *result* with a wall-clock budget. Sync values pass through."""
    if not inspect.isawaitable(result):
        return result
    try:
        return await asyncio.wait_for(result, timeout=seconds)
    except asyncio.TimeoutError as exc:
        raise TimeoutError(
            f"Plugin '{plugin_id}' {what} exceeded {seconds:.0f}s",
        ) from exc

    # pylint: enable=protected-access
