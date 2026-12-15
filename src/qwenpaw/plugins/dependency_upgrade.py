# -*- coding: utf-8 -*-
"""Explicit, durable upgrades for the shared plugin dependency environment."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
from uuid import uuid4

from packaging.utils import canonicalize_name, parse_wheel_filename

from ..utils.io_utils import get_sync_path_lock, run_sync_io
from ..utils.runtime_environment import CERTIFI_REQUIREMENT, require_pip

from .dependency_gate import (
    GateDecision,
    SharedDependencyError,
    parse_requirements_file,
)
from .execution.dependencies import (
    DependencySnapshot,
    _dependency_closure,
    host_module_affected,
)
from .wheel_additions import (
    WheelAddition,
    WheelFiles,
    copy_wheel,
    hash_wheel,
    validate_additions,
)


def _affected_host_modules(facts, rows, write_paths, records):
    return tuple(
        fact
        for fact in facts
        if os.path.realpath(fact.origin) in write_paths
        or any(witness[0] in write_paths for witness in fact.file_witness)
        or any(
            host_module_affected(row, (fact,), record_reads=records)
            for row in rows
        )
    )


def _core_requirements(installed, markers) -> tuple[str, ...]:
    """Keep host declarations distinct from installed providers' metadata."""
    return tuple(
        sorted(
            {
                str(requirement)
                for _, requirement in _dependency_closure(
                    installed.get("qwenpaw", {}).get("requires_dist", ()),
                    {},
                    markers,
                )
            },
        ),
    )


def _resolution_requirements(
    snapshot,
    requirements,
    *,
    proposed=None,
    changed=(),
) -> tuple[str, ...]:
    """Give pip the host parents affected by this install, not every host root."""
    goals = {*requirements, CERTIFI_REQUIREMENT}
    direct = {
        name
        for name, _ in _dependency_closure(
            goals - {CERTIFI_REQUIREMENT},
            {},
            snapshot.marker_environment,
        )
    }
    touched = set(changed) | direct
    for name, requirement in _dependency_closure(
        goals,
        snapshot.distributions,
        snapshot.marker_environment,
    ):
        row = snapshot.distributions.get(name)
        if row is None or not requirement.specifier.contains(
            row["version"],
            prereleases=True,
        ):
            touched.add(name)
    for root in _core_requirements(
        snapshot.distributions,
        snapshot.marker_environment,
    ):
        if any(
            touched.intersection(
                name
                for name, _ in _dependency_closure(
                    (root,),
                    inventory,
                    snapshot.marker_environment,
                )
            )
            for inventory in (
                snapshot.distributions,
                proposed if proposed is not None else snapshot.distributions,
            )
        ):
            goals.add(root)
    return tuple(sorted(goals))


def resolution_constraints(
    snapshot,
    requirements,
    immutable=None,
    protected=(),
    *,
    prefer_installed=True,
    soft_preferences=(),
):
    """Constraints never turn an unrelated declaration into an install goal."""
    immutable = immutable or {}
    requested = {}
    for name, req in _dependency_closure(
        requirements,
        snapshot.distributions,
        snapshot.marker_environment,
    ):
        requested.setdefault(name, []).append(req)
    values = set()
    for name, row in {**snapshot.distributions, **immutable}.items():
        if (
            name in protected
            or name in immutable
            or (
                prefer_installed
                and all(
                    req.specifier.contains(row["version"], prereleases=True)
                    for req in requested.get(name, ())
                )
            )
        ):
            values.add(f"{name}=={row['version']}")
    for name, req in _dependency_closure(
        _core_requirements(
            snapshot.distributions,
            snapshot.marker_environment,
        ),
        {},
        snapshot.marker_environment,
    ):
        if req.specifier:
            values.add(f"{name}{req.specifier}")
    if prefer_installed:
        for value in soft_preferences:
            values.add(value)
    return "".join(value + "\n" for value in sorted(values))


def _protected_providers(snapshot, context, managed_root):
    from .dependency_transaction import dependency_site_is_mutable

    protected, sites = set(), {}
    policy = context.to_mapping() if context is not None else None
    for name, row in snapshot.distributions.items():
        site = Path(row["metadata_path"]).parent
        key = str(site)
        if key not in sites:
            sites[key] = (
                context is not None and context.protected(site)
            ) or not dependency_site_is_mutable(
                site,
                snapshot.prefix,
                managed_root,
                policy,
            )
        if sites[key]:
            protected.add(name)
    return protected


@dataclass
class PreparedResolution:
    """Caller owns temporary wheels until stage copies and verifies them once."""

    source_revision: str
    environment_fingerprint: str
    context: dict | None
    requirements: tuple[str, ...]
    candidates: tuple
    wheels: tuple[WheelAddition, ...]
    preferences_failed: bool = False
    claimed: bool = False
    excluded_tokens: tuple = ()
    owner: object = field(default_factory=asyncio.current_task, repr=False)

    def claim(self, destination):
        if self.claimed:
            raise RuntimeError(
                "DEPENDENCY_PLAN_STALE: resolution already consumed.",
            )
        for item in self.wheels:
            target = destination / item.path.name
            if copy_wheel(item.path, target) != item.sha256:
                raise RuntimeError(
                    "DEPENDENCY_PLAN_STALE: prepared wheel changed.",
                )
            if hash_wheel(target) != item.sha256:
                raise RuntimeError(
                    "DEPENDENCY_PLAN_STALE: copied wheel changed.",
                )
        self.claimed = True


def _candidate_scope(candidates):
    return tuple(
        sorted(
            (row["plugin_id"], tuple(row["requirements"]), row["sites"])
            for row in candidates
        ),
    )


class DependencyUpgradeRequired(RuntimeError):
    """The source is retained, but replacing packages needs explicit apply."""

    def __init__(self, operation):
        self.operation = operation
        super().__init__(operation["message"])


def _refuse(code, message):
    raise SharedDependencyError(
        GateDecision(False, False, reason=message, reason_code=code),
    )


def _source_hash(root):
    from .execution.bootstrap import _hash_code_root

    for path in root.rglob("*"):
        if path.is_symlink():
            _refuse(
                "DEPENDENCY_PLAN_UNVERIFIED",
                "Plugin source contains a symlink.",
            )
    return _hash_code_root(root)


def install_result(record):
    """Use the ordinary install response after resumed source publication."""
    manifest = record.manifest
    return {
        "id": manifest.id,
        "name": manifest.name,
        "version": manifest.version,
        "description": manifest.description,
        "author": manifest.author,
        "loaded": record.status == "active",
        "status": record.status,
        "enabled": record.enabled,
        "diagnostics": list(record.diagnostics or []),
        "message": f"Plugin '{manifest.name}' installation: {record.status}.",
    }


def dependency_upgrades(loader):
    """One manager and operation namespace for HTTP and CLI callers."""
    manager = getattr(loader, "_dependency_upgrade_manager", None)
    if manager is None:
        manager = DependencyUpgradeManager(loader)
        loader._dependency_upgrade_manager = manager
    return manager


async def install_with_upgrade(loader, source_path, **kwargs):
    """Retain extracted uploads before their request staging is cleaned up."""
    try:
        return await loader.load_plugin_from_path(
            source_path=source_path,
            **kwargs,
        )
    except RuntimeError as exc:
        await stage_dependency_refusal(
            loader,
            source_path,
            exc,
            force=kwargs.get("force", False),
        )


async def stage_dependency_refusal(loader, source_path, error, *, force=False):
    """Install and repair share source retention and replacement decisions."""
    code = getattr(error, "reason_code", "") or getattr(
        getattr(error, "decision", None),
        "reason_code",
        "",
    )
    if code not in {
        "DEPENDENCY_RESTART_REQUIRED",
        "DEPENDENCY_UNSATISFIED",
    } and not any(
        value in str(error)
        for value in ("DEPENDENCY_RESTART_REQUIRED", "DEPENDENCY_UNSATISFIED")
    ):
        raise error
    operation = await dependency_upgrades(loader).stage(
        source_path,
        force=force,
        entry=getattr(error, "dependency_entry", None),
    )
    raise DependencyUpgradeRequired(operation) from error


class DependencyUpgradeManager:
    """Stage immutable wheels; publish only an explicitly approved operation."""

    def __init__(self, loader):
        from ..config.utils import get_config_path

        self.loader = loader
        self.root = get_config_path().parent / "dependency_upgrades"
        self._locks = {}

    def _directory(self, operation_id):
        if (
            not isinstance(operation_id, str)
            or len(operation_id) != 32
            or any(char not in "0123456789abcdef" for char in operation_id)
        ):
            raise FileNotFoundError("Dependency operation not found.")
        path = self.root / operation_id
        if path.is_symlink() or not (path / "operation.json").is_file():
            raise FileNotFoundError("Dependency operation not found.")
        return path

    def _read(self, operation_id):
        from .dependency_transaction import authenticate_plan

        directory = self._directory(operation_id)
        operation = json.loads((directory / "operation.json").read_text())
        authenticate_plan(directory, operation)
        from .dependency_transaction import reconcile_commit

        version = operation.get("policy_version", 1)
        if version not in (1, 2, 3):
            raise RuntimeError(
                "DEPENDENCY_PLAN_UNVERIFIED: unsupported dependency policy.",
            )
        reconcile_commit(directory, operation)
        started = (
            operation.get("approved")
            or (directory / "journal.json").exists()
            or operation.get("worker_pid")
            or operation["status"]
            in {"waiting_restart", "applying", "repair_required"}
        )
        if (
            version < 3
            and operation["status"] == "needs_confirmation"
            and not started
        ):
            operation.update(
                status="failed",
                error={
                    "code": "DEPENDENCY_PLAN_STALE",
                    "message": "Dependency policy changed; retry installation.",
                },
            )
            self._save(directory, operation)
        return operation

    @staticmethod
    def _save(directory, operation):
        from .dependency_transaction import atomic_json

        atomic_json(directory / "operation.json", operation)

    @staticmethod
    def _public(operation):
        keys = (
            "id",
            "plugin_id",
            "status",
            "changes",
            "affected_instances",
            "requires_restart",
            "result",
            "message",
            "error",
            "retryable",
            "instructions",
        )
        return {key: operation.get(key) for key in keys}

    def status(self, operation_id):
        return self._public(self._read(operation_id))

    def start_maintenance_worker(self, operation_id):
        """Start an approved worker that waits for its CLI parent to exit."""
        directory = self._directory(operation_id)
        operation = self._read(operation_id)
        if operation["status"] != "waiting_restart" or not operation.get(
            "approved",
        ):
            raise RuntimeError(
                "Dependency operation is not awaiting maintenance.",
            )
        _launch_maintenance_worker(directory, operation)
        result = self._public(operation)
        result["message"] = (
            "Maintenance starts when this CLI exits. "
            "Query this operation for its result."
        )
        return result

    def cancel(self, operation_id):
        directory = self._directory(operation_id)
        from .dependency_transaction import operation_lock

        with operation_lock(directory):
            operation = self._read(operation_id)
            if operation["status"] == "cancelled":
                return self._public(operation)
            if operation["status"] not in {
                "needs_confirmation",
                "waiting_restart",
            } or operation.get("worker_pid"):
                raise RuntimeError(
                    "Dependency operation cannot be cancelled while applying.",
                )
            operation.update(
                status="cancelled",
                message="Dependency upgrade cancelled.",
                retryable=False,
            )
            self._save(directory, operation)
            for name in ("source", "wheels", "payload"):
                shutil.rmtree(directory / name, ignore_errors=True)
            return self._public(operation)

    async def _binding(self, source, entry=None):
        _, manifest = await run_sync_io(
            self.loader.read_source_manifest,
            source,
        )
        compatible, message = self.loader._check_version_compatibility(
            manifest,
        )
        if not compatible:
            _refuse("DEPENDENCY_PLAN_UNVERIFIED", message)
        return await run_sync_io(
            self.loader.backend_resolver.resolve_registration
            if entry == "backend"
            else self.loader.backend_resolver.resolve,
            source,
            manifest,
        )

    async def _environment(self, binding, snapshot, operation=None):
        from .dependency_context import DependencyEnvironmentContext

        factory = getattr(binding.backend, "dependency_environment", None)
        context = (
            await run_sync_io(
                factory,
                binding.description,
                snapshot,
            )
            if factory is not None
            else await run_sync_io(
                DependencyEnvironmentContext.from_snapshot,
                snapshot,
            )
        )
        if factory is None:
            target_factory = getattr(
                binding.backend,
                "dependency_install_target",
                None,
            )
            if target_factory is not None:
                context = replace(
                    context,
                    install_target=await run_sync_io(
                        target_factory,
                        binding.description,
                        snapshot,
                    ),
                )
        if (
            operation is not None
            and operation.get("dependency_context") is not None
        ):
            pinned = DependencyEnvironmentContext.from_mapping(
                operation["dependency_context"],
            )
            if context.to_mapping() != pinned.to_mapping():
                raise RuntimeError(
                    "DEPENDENCY_PLAN_STALE: dependency context changed.",
                )
        return context

    async def _legacy_prepare_consumer_targets(self):
        """Capture every installed backend's roots before maintenance locks."""
        targets = []
        for manifest, source in await run_sync_io(
            self.loader.discover_plugins,
        ):
            binding = await run_sync_io(
                self.loader.backend_resolver.resolve,
                source,
                manifest,
            )
            prepare = getattr(
                binding.backend,
                "prepare_dependency_targets",
                None,
            )
            if prepare is not None:
                targets.append(await prepare(binding.description))
        return targets

    async def _legacy_consumers(self, binding, snapshot):
        """Collect all consumers within one stable, ordered observation."""
        from .install_lock import environment_observation

        prepared = await self._legacy_prepare_consumer_targets()
        roots = tuple(
            dict.fromkeys(
                (
                    *(snapshot.dependency_sites or ()),
                    *(root for row in prepared for root in row.targets),
                    *(
                        site
                        for use in self.loader.registry.dependency_usage.snapshot().uses
                        if use.environment is not None
                        for site in use.environment.sites
                    ),
                ),
            ),
        )
        async with environment_observation(roots):
            for row in prepared:
                row.validate()
            return await self._legacy_collect_consumers(binding, snapshot)

    async def _legacy_collect_consumers(self, binding, snapshot):
        """Installed declarations participate even when currently inactive."""
        consumers = []
        environments = {}
        plugin_id = binding.description.manifest.id
        for manifest, source in await run_sync_io(
            self.loader.discover_plugins,
        ):
            if manifest.id == plugin_id:
                continue
            other = await run_sync_io(
                self.loader.backend_resolver.resolve,
                source,
                manifest,
            )
            prepared = await other.backend.prepare_dependency_targets(
                other.description,
            )
            key = (type(other.backend), tuple(map(str, prepared.targets)))
            if key not in environments:
                environments[key] = await other.backend.audit_dependencies(
                    replace(other.description, requirements=()),
                )
            observed = environments[key]
            if set(observed.dependency_sites or ()).intersection(
                snapshot.dependency_sites or (),
            ):
                consumers.append(
                    {
                        "plugin_id": manifest.id,
                        "instance_id": None,
                        "generation": None,
                        "origin": "installed",
                        "active": False,
                        "source_revision": await run_sync_io(
                            _source_hash,
                            source,
                        ),
                        "requirements": list(other.description.requirements),
                        "environment": observed.to_mapping(),
                    },
                )
        for use in self.loader.registry.dependency_usage.snapshot().uses:
            if use.plugin_id == plugin_id and use.origin != "host":
                continue
            if use.environment is None:
                # Unknown host history only matters for a real replacement;
                # stage conservatively requests offline maintenance below.
                if use.origin == "host":
                    consumers.append(
                        {
                            "plugin_id": use.plugin_id,
                            "instance_id": use.instance_id,
                            "generation": use.generation,
                            "origin": use.origin,
                            "active": use.active,
                            "source_revision": use.source_revision,
                            "requirements": list(use.requirements or ()),
                            "environment": snapshot.to_mapping(),
                            "unknown": True,
                        },
                    )
                continue
            if set(use.environment.sites).intersection(
                snapshot.dependency_sites or (),
            ):
                consumers.append(
                    {
                        "plugin_id": use.plugin_id,
                        "instance_id": use.instance_id,
                        "generation": use.generation,
                        "origin": use.origin,
                        "active": use.active,
                        "source_revision": use.source_revision,
                        "requirements": list(use.requirements or ()),
                        "environment": (
                            use.snapshot.to_mapping()
                            if use.snapshot is not None
                            else (
                                (
                                    await self.loader._python_backend.audit_dependencies(
                                        replace(
                                            use.read_context.description,
                                            requirements=(),
                                        ),
                                    )
                                ).to_mapping()
                                if use.read_context is not None
                                else snapshot.to_mapping()
                            )
                        ),
                    },
                )
        host = snapshot.distributions.get("qwenpaw")
        if host:
            consumers.append(
                {
                    "plugin_id": "qwenpaw",
                    "instance_id": None,
                    "generation": None,
                    "origin": "host",
                    "active": True,
                    "source_revision": host["version"],
                    "requirements": [f"qwenpaw=={host['version']}"],
                    "environment": snapshot.to_mapping(),
                },
            )
        return consumers

    async def _consumer_candidates(self, binding, snapshot):
        """Cheap declarations and current coordination roots, never full audits."""
        result = []
        resolver = self.loader.backend_resolver
        for manifest, source in await run_sync_io(
            self.loader.discover_plugins,
        ):
            if manifest.id == binding.description.manifest.id:
                continue
            try:
                entries = await run_sync_io(
                    resolver.describe_candidates,
                    source,
                    manifest,
                )
                for candidate in entries:
                    prepared = (
                        await candidate.backend.prepare_dependency_targets(
                            candidate.description,
                        )
                    )
                    prepared.validate()
                    result.append(
                        {
                            "binding": candidate,
                            "prepared": prepared,
                            "plugin_id": manifest.id,
                            "source": source,
                            "requirements": candidate.description.requirements,
                            "sites": tuple(map(str, prepared.targets)),
                        },
                    )
            except (RuntimeError, ValueError, OSError):
                result.append(
                    {
                        "plugin_id": manifest.id,
                        "source": source,
                        "requirements": (),
                        "sites": (),
                        "risk": f"{manifest.id}: inactive dependency environment unavailable; verify before enabling.",
                    },
                )
        return result

    @staticmethod
    def _candidate_related(row, snapshot, changes=None):
        if not set(row["sites"]).intersection(snapshot.dependency_sites or ()):
            return False
        if changes is None or not set(row["sites"]) <= set(snapshot.sites):
            return True
        try:
            return bool(
                set(changes).intersection(
                    name
                    for name, _ in _dependency_closure(
                        row["requirements"],
                        snapshot.distributions,
                        snapshot.marker_environment,
                        verify_sources=False,
                    )
                ),
            )
        except (ValueError, TypeError, KeyError):
            row[
                "risk"
            ] = f"{row['plugin_id']}: dependency scope unavailable; verify before enabling."
            return True

    @staticmethod
    def _soft_preferences(candidates, snapshot):
        values = set()
        for row in candidates:
            if not set(row["sites"]) <= set(
                snapshot.sites,
            ) or not DependencyUpgradeManager._candidate_related(
                row,
                snapshot,
            ):
                continue
            preferences = set()
            try:
                for name, req in _dependency_closure(
                    row["requirements"],
                    snapshot.distributions,
                    snapshot.marker_environment,
                    verify_sources=False,
                ):
                    if req.specifier:
                        preferences.add(f"{name}{req.specifier}")
            except (ValueError, TypeError, KeyError):
                row[
                    "risk"
                ] = f"{row['plugin_id']}: dependency preference unavailable; verify before enabling."
            else:
                values.update(preferences)
        return tuple(sorted(values))

    async def _prepare_host_targets(self, binding):
        uses = self.loader.registry.dependency_usage.snapshot().uses
        if not any(
            use.origin == "host" or use.read_context is not None
            for use in uses
        ):
            return None
        return await self.loader._python_backend.prepare_dependency_targets(
            binding.description,
        )

    async def _prepare_consumer_targets(self, operation=None, snapshot=None):
        if operation is None or operation.get("policy_version", 2) < 3:
            return await self._legacy_prepare_consumer_targets()
        binding = await self._binding(
            self._directory(operation["id"]) / "source",
            operation.get("dependency_entry"),
        )
        candidates = await self._consumer_candidates(binding, snapshot)
        targets = [
            row["prepared"]
            for row in candidates
            if self._candidate_related(
                row,
                snapshot,
                {change["name"] for change in operation["changes"]},
            )
        ]

        host = await self._prepare_host_targets(binding)
        if host is not None:
            targets.append(host)
        return targets

    async def _consumers(
        self,
        binding,
        snapshot,
        *,
        operation=None,
        candidates=None,
        changes=None,
        payload_paths=(),
        excluded_tokens=(),
    ):
        if operation is not None and operation.get("policy_version", 2) < 3:
            return await self._legacy_consumers(binding, snapshot)
        if operation is not None:
            changes = {
                row["name"]: operation["proposed"][row["name"]]
                for row in operation["changes"]
            }
            payload_paths = operation["payload"]
        if candidates is None:
            candidates = await self._consumer_candidates(binding, snapshot)
        related = [
            row
            for row in candidates
            if self._candidate_related(
                row,
                snapshot,
                changes,
            )
        ]
        from .install_lock import environment_observation

        host = await self._prepare_host_targets(binding)

        roots = tuple(
            dict.fromkeys(
                (
                    *(snapshot.dependency_sites or ()),
                    *(host.targets if host is not None else ()),
                    *(
                        root
                        for row in related
                        for root in row["prepared"].targets
                    ),
                    *(
                        site
                        for use in self.loader.registry.dependency_usage.snapshot().uses
                        if use.environment is not None
                        and set(use.environment.sites).intersection(
                            snapshot.dependency_sites or (),
                        )
                        for site in use.environment.sites
                    ),
                ),
            ),
        )
        async with environment_observation(roots):
            if host is not None:
                host.validate()
            for row in related:
                row["prepared"].validate()
            return await self._collect_consumers(
                binding,
                snapshot,
                candidates=related,
                changes=changes,
                payload_paths=payload_paths,
                excluded_tokens=excluded_tokens,
                host_sites=tuple(map(str, host.targets))
                if host is not None
                else (),
            )

    async def _collect_consumers(
        self,
        binding,
        snapshot,
        *,
        candidates,
        changes,
        payload_paths,
        excluded_tokens=(),
        host_sites=(),
    ):
        consumers, environments = [], {}
        records = {}
        if isinstance(payload_paths, dict):
            for path, entry in payload_paths.get("new", {}).items():
                if Path(path).name == "RECORD":
                    records[str(Path(path).parent)] = await run_sync_io(
                        (
                            binding.description.source_path.parent
                            / entry["payload"]
                        ).read_text,
                        encoding="utf-8",
                    )

        for row in candidates:
            if row.get("risk"):
                continue
            candidate = row["binding"]
            other = await run_sync_io(
                candidate.refresh,
                row["source"],
                candidate.description.manifest,
            )
            row["prepared"].validate()
            key = (type(other.backend), row["sites"])
            if key not in environments:
                environments[key] = await other.backend.audit_dependencies(
                    replace(other.description, requirements=()),
                )
            observed = environments[key]
            if set(observed.dependency_sites or ()).intersection(
                snapshot.dependency_sites or (),
            ):
                consumers.append(
                    {
                        "plugin_id": row["plugin_id"],
                        "instance_id": None,
                        "generation": None,
                        "origin": "installed",
                        "active": False,
                        "source_revision": await run_sync_io(
                            _source_hash,
                            row["source"],
                        ),
                        "requirements": list(row["requirements"]),
                        "environment": observed.to_mapping(),
                    },
                )
        changed_sites = {
            str(Path(row["metadata_path"]).parent)
            for row in (changes.values() if isinstance(changes, dict) else ())
            if row is not None
        }
        write_paths = (
            set(payload_paths.get("old", ()))
            | set(payload_paths.get("new", ()))
            if isinstance(payload_paths, dict)
            else set()
        )
        rows = (
            changes.values()
            if isinstance(changes, dict)
            else (
                snapshot.distributions[name]
                for name in changes or ()
                if name in snapshot.distributions
            )
        )
        changed_rows = tuple(row for row in rows if row is not None)
        for use in self.loader.registry.dependency_usage.snapshot().uses:
            if (
                use.origin != "host"
                and use.declaration_token in excluded_tokens
            ):
                continue
            host_actor = use.origin == "host" or use.read_context is not None
            if use.environment is not None and changed_sites:
                visible = host_sites if host_actor else use.environment.sites
                physical = any(
                    value in write_paths
                    for fact in use.host_modules
                    for value in (
                        fact.origin,
                        *(witness[0] for witness in fact.file_witness),
                    )
                )
                if not changed_sites.intersection(visible) and not physical:
                    continue
            if use.environment is None:
                if use.origin != "host" and not (use.active or use.pending):
                    continue
                evidence, unknown = snapshot, True
            elif host_actor or set(use.environment.sites).intersection(
                snapshot.dependency_sites or (),
            ):
                evidence, unknown = use.snapshot, False
                if evidence is None:
                    # Reuse this observation only for the same current interpreter.
                    # Private environments retain their own write evidence.
                    if use.read_context is not None:
                        description = use.read_context.description
                        key = ("host", use.environment.sites)
                        if key not in environments:
                            environments[
                                key
                            ] = await self.loader._python_backend.audit_dependencies(
                                replace(description, requirements=()),
                            )
                        evidence = environments[key]
                    else:
                        evidence = snapshot
            else:
                continue
            facts = getattr(use, "host_modules", ())
            if facts and changes is not None:
                facts = await run_sync_io(
                    _affected_host_modules,
                    facts,
                    changed_rows,
                    write_paths,
                    records,
                )
                if not facts and not unknown:
                    continue
            consumers.append(
                {
                    "plugin_id": use.plugin_id,
                    "instance_id": use.instance_id,
                    "generation": use.generation,
                    "origin": use.origin,
                    "active": use.active,
                    "pending": use.pending,
                    "admission_id": (
                        use.declaration_token.identity
                        if use.declaration_token is not None
                        else None
                    ),
                    "source_revision": use.source_revision,
                    "requirements": list(use.requirements or ()),
                    "environment": evidence.to_mapping(),
                    **({"unknown": True} if unknown else {}),
                    **(
                        {"host_facts": [asdict(fact) for fact in facts]}
                        if facts
                        else {}
                    ),
                },
            )
        host = snapshot.distributions.get("qwenpaw")
        if host:
            consumers.append(
                {
                    "plugin_id": "qwenpaw",
                    "instance_id": None,
                    "generation": None,
                    "origin": "host",
                    "active": True,
                    "source_revision": host["version"],
                    "requirements": [f"qwenpaw=={host['version']}"],
                    "environment": snapshot.to_mapping(),
                },
            )
        return consumers

    def _reviewed_usage(
        self,
        consumers,
        *,
        offline=False,
        sites=(),
        excluded_tokens=(),
        policy_version=2,
    ):
        """Bind confirmation to declarations and exact runtime generations."""

        def identity(row):
            environment = row.get("environment")
            if environment is not None:
                environment = {
                    "executable": environment["executable"],
                    "sites": sorted(environment["dependency_sites"] or ()),
                    "marker_environment": environment["marker_environment"],
                }
            return {
                **{
                    key: row.get(key)
                    for key in (
                        "plugin_id",
                        "source_revision",
                        "instance_id",
                        "generation",
                        "origin",
                        "active",
                        "pending",
                    )
                },
                **(
                    {"admission_id": row.get("admission_id")}
                    if policy_version >= 3
                    else {}
                ),
                "requirements": sorted(row.get("requirements") or ()),
                "environment": environment,
                **(
                    {"host_facts": row["host_facts"]}
                    if row.get("host_facts")
                    else {}
                ),
            }

        rows = [
            identity(row)
            for row in consumers
            if not offline
            or row["origin"] == "installed"
            or (row["origin"] == "host" and row["plugin_id"] == "qwenpaw")
        ]
        uses = []
        if not offline:
            relevant_ids = {row["plugin_id"] for row in consumers}
            for use in self.loader.registry.dependency_usage.snapshot().uses:
                if (
                    use.origin != "host"
                    and use.declaration_token in excluded_tokens
                ):
                    continue
                if use.plugin_id not in relevant_ids:
                    continue
                environment = use.environment
                if (
                    sites
                    and environment is not None
                    and not set(environment.sites).intersection(sites)
                ):
                    continue
                uses.append(
                    identity(
                        {
                            "plugin_id": use.plugin_id,
                            "source_revision": use.source_revision,
                            "instance_id": use.instance_id,
                            "generation": use.generation,
                            "origin": use.origin,
                            "active": use.active,
                            "pending": use.pending,
                            "admission_id": (
                                use.declaration_token.identity
                                if use.declaration_token is not None
                                else None
                            ),
                            "requirements": use.requirements,
                            "environment": (
                                {
                                    "executable": environment.executable,
                                    "dependency_sites": environment.sites,
                                    "marker_environment": dict(
                                        environment.marker_environment,
                                    ),
                                }
                                if environment is not None
                                else None
                            ),
                        },
                    ),
                )
        normalize = lambda values: sorted(
            {json.dumps(value, sort_keys=True) for value in values},
        )
        return {"consumers": normalize(rows), "uses": normalize(uses)}

    def _check_reviewed_usage(
        self,
        operation,
        consumers,
        *,
        offline=False,
        allow_stopped=False,
    ):
        consumers = self._affected(
            consumers,
            {
                row["name"]: operation["proposed"][row["name"]]
                for row in operation["changes"]
            },
        )
        current = self._reviewed_usage(
            consumers,
            offline=offline,
            sites=operation["environment"]["dependency_sites"],
            policy_version=operation.get("policy_version", 2),
        )
        if offline:
            reviewed = self._reviewed_usage(
                operation["consumers"],
                offline=True,
                policy_version=operation.get("policy_version", 2),
            )
        else:
            reviewed = operation["reviewed_usage"]
        if operation.get("policy_version", 2) >= 3:
            if offline:
                persistent = lambda row: row["origin"] == "installed" or (
                    row["origin"] == "host" and row["plugin_id"] == "qwenpaw"
                )
                scope = sorted(
                    {row["plugin_id"] for row in consumers if persistent(row)},
                )
                confirmed = sorted(
                    {
                        row["plugin_id"]
                        for row in operation["consumers"]
                        if persistent(row)
                    },
                )
            else:
                scope = sorted({row["plugin_id"] for row in consumers})
                confirmed = operation["reviewed_usage"]["consumer_scope"]
            if not (
                set(scope) <= set(confirmed)
                if allow_stopped
                else scope == confirmed
            ):
                raise RuntimeError(
                    "DEPENDENCY_PLAN_STALE: shared consumer scope changed.",
                )
        matches = all(
            (
                set(current[key]) <= set(reviewed[key])
                if allow_stopped
                else current[key] == reviewed[key]
            )
            for key in current
        )
        if not matches:
            raise RuntimeError(
                "DEPENDENCY_PLAN_STALE: shared consumers changed after review; prepare a new confirmation.",
            )

    @staticmethod
    def _check_core(inventory, markers, installed, changes):
        changed = {row["name"] for row in changes}
        for root in _core_requirements(installed, markers):
            if any(
                changed.intersection(
                    name
                    for name, _ in _dependency_closure((root,), graph, markers)
                )
                for graph in (installed, inventory)
            ):
                DependencyUpgradeManager._compatible(
                    (root,),
                    inventory,
                    markers,
                )

    @staticmethod
    def _affected(consumers, changed):
        result = []
        for consumer in consumers:
            environment = consumer["environment"]
            requirements = consumer["requirements"]
            visible = {
                name
                for name, row in changed.items()
                if row is None
                or str(Path(row["metadata_path"]).parent)
                in environment["dependency_sites"]
            }
            if consumer["origin"] == "host":
                relevant = {
                    name
                    for name, row in environment["distributions"].items()
                    if row.get("loaded_modules")
                }
                if consumer["plugin_id"] == "qwenpaw":
                    requirements = (
                        environment["distributions"]
                        .get("qwenpaw", {})
                        .get("requires_dist", ())
                    )
                    relevant.update(
                        name
                        for name, _ in _dependency_closure(
                            requirements,
                            environment["distributions"],
                            environment["marker_environment"],
                        )
                    )
            else:
                relevant = {
                    name
                    for name, _ in _dependency_closure(
                        requirements,
                        environment["distributions"],
                        environment["marker_environment"],
                    )
                }
            worker_site = (
                consumer["origin"] == "runtime"
                and consumer["active"]
                and any(
                    row is not None
                    and str(Path(row["metadata_path"]).parent)
                    in environment["dependency_sites"]
                    for row in changed.values()
                )
            )
            if (
                consumer.get("unknown")
                or consumer.get("host_facts")
                or worker_site
                or relevant.intersection(visible)
            ):
                result.append(consumer)
        return result

    @staticmethod
    def _warnings(consumers, inventory, changed):
        warnings = set()
        for consumer in consumers:
            if consumer["origin"] == "host":
                continue
            environment = consumer["environment"]
            merged = dict(environment["distributions"])
            order = {
                site: index for index, site in enumerate(environment["sites"])
            }
            for name, row in inventory.items():
                site = str(Path(row["metadata_path"]).parent)
                previous = merged.get(name)
                if site in order and (
                    previous is None
                    or order[site]
                    <= order.get(
                        str(Path(previous["metadata_path"]).parent),
                        len(order),
                    )
                ):
                    merged[name] = row
            for name, req in _dependency_closure(
                consumer["requirements"],
                merged,
                environment["marker_environment"],
            ):
                if name in changed and not req.specifier.contains(
                    merged[name]["version"],
                    prereleases=True,
                ):
                    warnings.add(
                        f"{consumer['plugin_id']}: {req}; planned {merged[name]['version']}. "
                        "Compatibility is not verified.",
                    )
        return sorted(warnings)

    @staticmethod
    def _compatible(requirements, inventory, markers):
        try:
            for name, requirement in _dependency_closure(
                requirements,
                inventory,
                markers,
            ):
                row = inventory.get(name)
                if row is None or not requirement.specifier.contains(
                    row["version"],
                    prereleases=True,
                ):
                    _refuse(
                        "DEPENDENCY_CONFLICT",
                        f"Shared requirements cannot be satisfied: {requirement}.",
                    )
        except (ValueError, TypeError, KeyError):
            _refuse(
                "DEPENDENCY_PLAN_UNVERIFIED",
                "Shared requirement metadata cannot be verified.",
            )

    @staticmethod
    def _prepare_source(source_path, directory):
        source_path = Path(source_path).resolve()
        revision = _source_hash(source_path)
        directory.mkdir(parents=True, mode=0o700)
        source = directory / "source"
        shutil.copytree(source_path, source)
        if _source_hash(source) != revision:
            _refuse(
                "DEPENDENCY_PLAN_STALE",
                "Plugin source changed during preparation; retry installation.",
            )
        return revision

    @staticmethod
    def _prepare_resolution(
        directory,
        snapshot,
        requirements,
        requirements_path,
        context=None,
        *,
        soft_preferences=(),
        prefer_installed=True,
    ):
        from packaging.requirements import Requirement

        from .dependency_transaction import (
            environment_fingerprint,
        )

        requirements = [*requirements, CERTIFI_REQUIREMENT]
        immutable = (
            context.immutable_providers(requirements, snapshot)
            if context is not None
            else {}
        )
        protected = _protected_providers(
            snapshot,
            context,
            directory.parent.parent / "plugin_runtime",
        )
        protected.update(immutable)
        for value in requirements:
            requirement = Requirement(value)
            if requirement.marker and not requirement.marker.evaluate(
                {**snapshot.marker_environment, "extra": ""},
            ):
                continue
            name = canonicalize_name(requirement.name)
            if name in immutable and not requirement.specifier.contains(
                immutable[name]["version"],
                prereleases=True,
            ):
                context.refuse_immutable_provider(name, immutable[name])
            row = snapshot.distributions.get(name) or immutable.get(name)
            if name in protected and not requirement.specifier.contains(
                row["version"],
                prereleases=True,
            ):
                _refuse(
                    "DEPENDENCY_ENVIRONMENT_PROTECTED",
                    f"{name} {row['version']} is "
                    f"bundled or environment-managed, but {requirement} is "
                    "required. Update the desktop app or use the "
                    "environment owner's package manager.",
                )

        fingerprint = environment_fingerprint(snapshot.to_mapping())
        wheels_dir = directory / "wheels"
        wheels_dir.mkdir()
        resolver = directory / "requirements.txt"
        # Resolve host dependencies without acquiring a new QwenPaw wheel.
        resolver.write_text(
            "".join(str(value) + "\n" for value in requirements),
            encoding="utf-8",
        )
        constraints = directory / "constraints.txt"
        constraints.write_text(
            resolution_constraints(
                snapshot,
                requirements,
                immutable=immutable,
                protected=protected,
                soft_preferences=soft_preferences,
                prefer_installed=prefer_installed,
            ),
            encoding="utf-8",
        )
        (directory / "required-constraints.txt").write_text(
            resolution_constraints(
                snapshot,
                requirements,
                immutable=immutable,
                protected=protected,
                prefer_installed=False,
            ),
            encoding="utf-8",
        )
        command = [
            (
                context.python_executable
                if context is not None
                else snapshot.executable
            ),
            "-I",
            "-B",
            "-m",
            "pip",
            "wheel",
            "--disable-pip-version-check",
            "--no-input",
            "--wheel-dir",
            str(wheels_dir),
            "--constraint",
            str(constraints),
            "-r",
            str(resolver),
        ]
        if requirements_path is not None and requirements_path.is_file():
            command.extend(["-r", str(requirements_path)])
        return fingerprint, command

    @classmethod
    def _prepare_payload(
        cls,
        directory,
        snapshot,
        requirements,
        target,
        context=None,
        wheel_tags=None,
    ):
        from .dependency_maintenance import canonical

        requirements = [*requirements, CERTIFI_REQUIREMENT]
        immutable = (
            context.immutable_providers(
                requirements,
                snapshot,
                resolved=(
                    str(parse_wheel_filename(path.name)[0])
                    for path in (directory / "wheels").glob("*.whl")
                ),
            )
            if context is not None
            else {}
        )
        from .execution.dependencies import _installed_metadata

        _rows, invalid, _observed = _installed_metadata(snapshot.sites)
        wheels = []
        changed = {}
        for path in sorted((directory / "wheels").glob("*.whl")):
            name, version, _, _ = parse_wheel_filename(path.name)
            name = str(name)
            old = snapshot.distributions.get(name)
            if old and old["version"] == str(version):
                continue
            if name in immutable:
                context.refuse_immutable_provider(name, immutable[name])
            if name in changed:
                _refuse(
                    "DEPENDENCY_PLAN_UNVERIFIED",
                    "Duplicate wheel provider in dependency plan.",
                )
            changed[name] = old
            wheels.append(
                WheelAddition(
                    path,
                    hash_wheel(path),
                ),
            )
        if not changed:
            _refuse(
                "DEPENDENCY_PLAN_UNVERIFIED",
                "No dependency replacement was resolved.",
            )
        # Archive validation is shared with online additions. Physical
        # collisions are checked below against exact installed ownership.
        clean = replace(
            snapshot,
            sites=(
                tuple(map(str, context.immutable_roots))
                if context is not None
                else ()
            ),
            supported_tags=wheel_tags or snapshot.supported_tags,
            executable=(
                context.python_executable
                if context is not None
                else snapshot.executable
            ),
            distributions={
                name: row
                for name, row in snapshot.distributions.items()
                if name not in changed
            },
        )
        with ExitStack() as buffers:
            files = buffers.enter_context(WheelFiles())
            files, proposed = validate_additions(
                tuple(wheels),
                clean,
                Path(target),
                files=files,
            )
            # A hard-only resolver retry may select newer compatible packages.
            # Keep an installed provider whenever the whole requested closure still
            # works with its own metadata; downloading a wheel does not mandate a write.
            retained = set()
            for name, old in changed.items():
                if old is None:
                    continue
                candidate = {**proposed.distributions, name: old}
                try:
                    cls._compatible(
                        requirements,
                        candidate,
                        snapshot.marker_environment,
                    )
                except SharedDependencyError:
                    continue
                proposed = replace(proposed, distributions=candidate)
                retained.add(name)
            if retained:
                changed = {
                    name: old
                    for name, old in changed.items()
                    if name not in retained
                }
                wheels = [
                    wheel
                    for wheel in wheels
                    if str(parse_wheel_filename(wheel.path.name)[0])
                    not in retained
                ]
                files.close()
                files = buffers.enter_context(WheelFiles())
                files, proposed = validate_additions(
                    tuple(wheels),
                    replace(
                        clean,
                        distributions={
                            name: row
                            for name, row in snapshot.distributions.items()
                            if name not in changed
                        },
                    ),
                    Path(target),
                    files=files,
                )
            if not changed:
                _refuse(
                    "DEPENDENCY_PLAN_UNVERIFIED",
                    "No dependency replacement was resolved.",
                )
            for name in changed.keys() & invalid.keys():
                _refuse(
                    invalid[name],
                    f"Cannot safely replace ambiguous provider: {name}.",
                )
            destinations = {}
            changes = []
            for name in changed:
                old, row = changed[name], proposed.distributions[name]
                site = canonical(
                    Path(old["metadata_path"]).parent if old else target,
                )
                if context is not None and context.protected(site):
                    _refuse(
                        "DEPENDENCY_ENVIRONMENT_PROTECTED",
                        "Bundled dependencies cannot be replaced; update the desktop app.",
                    )
                destinations[name] = str(site)
                proposed.distributions[name]["metadata_path"] = str(
                    site / Path(row["metadata_path"]).name,
                )
                changes.append(
                    {
                        "name": name,
                        "current_version": old["version"] if old else None,
                        "target_version": row["version"],
                    },
                )
            inventory = dict(proposed.distributions)
            cls._compatible(
                requirements,
                inventory,
                snapshot.marker_environment,
            )
            from .dependency_transaction import prepare_payload

            payload = prepare_payload(
                directory,
                snapshot.to_mapping(),
                changed,
                destinations,
                files,
                [
                    (
                        item.to_mapping()
                        if hasattr(item, "to_mapping")
                        else {
                            "path": str(item.path),
                            "sha256": item.sha256,
                        }
                    )
                    for item in wheels
                ],
                context.to_mapping() if context is not None else None,
            )
            return changed, changes, inventory, payload

    @classmethod
    def _seal_operation(cls, directory, operation):
        from .dependency_transaction import authenticate_plan

        retain_maintenance_assets(directory, operation, operation["runtime"])
        with get_sync_path_lock(directory.parent / ".key"):
            authenticate_plan(directory, operation, seal=True)
        cls._save(directory, operation)

    async def stage(
        self,
        source_path,
        force=False,
        *,
        prepared=None,
        entry=None,
    ):
        """Prepare a plan under the shared install timeout and cancellation."""
        async with self.loader._dependency_install_scope(Path(source_path)):
            return await self._stage(source_path, force, prepared, entry)

    @staticmethod
    async def _installation_requirements(runtime, selected, target):
        """Include each entry whose packages will share the installation site."""
        from .dependency_requirements import host_requirements

        registration = runtime.registration
        public = registration or (
            runtime
            if not runtime.description.manifest.entry.descriptor
            else None
        )
        requirements = []
        for binding in (runtime, registration):
            if binding is None:
                continue
            if binding is not selected:
                roots = await binding.backend.prepare_dependency_targets(
                    binding.description,
                )
                roots.validate()
                if target not in roots.targets:
                    continue
            description = binding.description
            requirements.extend(description.requirements)
            if (
                binding is public
                and description.manifest.optional_dependencies
            ):
                requirements.extend(
                    await run_sync_io(host_requirements, description.manifest),
                )
        return requirements

    async def _stage(self, source_path, force, prepared, entry):
        operation_id = uuid4().hex
        directory = self.root / operation_id
        try:
            source = directory / "source"
            revision = await run_sync_io(
                self._prepare_source,
                source_path,
                directory,
            )
            runtime = await self._binding(source)
            registration = runtime.registration
            binding = (
                registration
                if entry == "backend" and registration
                else runtime
            )
            plugin_id = binding.description.manifest.id
            path = binding.description.requirements_path
            if path is not None:
                parsed = await run_sync_io(parse_requirements_file, path)
                if parsed.unsupported:
                    _refuse(
                        "DEPENDENCY_PLAN_UNVERIFIED",
                        "Unsupported dependency declarations: "
                        + ", ".join(parsed.unsupported),
                    )
            snapshot = await binding.backend.audit_dependencies(
                binding.description,
            )
            if (
                not isinstance(snapshot, DependencySnapshot)
                or not snapshot.dependency_sites
            ):
                _refuse(
                    "DEPENDENCY_PLAN_UNVERIFIED",
                    "Actual dependency environment is unavailable.",
                )
            candidates = await self._consumer_candidates(binding, snapshot)
            soft_preferences = self._soft_preferences(candidates, snapshot)
            context = await self._environment(binding, snapshot)
            target = context.install_target
            if target is None:
                _refuse(
                    "DEPENDENCY_PLAN_UNVERIFIED",
                    "The dependency installation site is ambiguous.",
                )
            declared = await self._installation_requirements(
                runtime,
                binding,
                target,
            )
            wheel_tags = await run_sync_io(context.inspect_executor)
            requirements = await run_sync_io(
                _resolution_requirements,
                snapshot,
                declared,
            )
            excluded_tokens = ()
            if prepared is not None:
                from .dependency_transaction import environment_fingerprint

                if (
                    not isinstance(prepared, PreparedResolution)
                    or prepared.owner is not asyncio.current_task()
                    or prepared.claimed
                    or prepared.source_revision != revision
                ):
                    _refuse(
                        "DEPENDENCY_PLAN_STALE",
                        "Prepared resolution inputs changed.",
                    )
                excluded_tokens = prepared.excluded_tokens
                if (
                    prepared.environment_fingerprint
                    == await run_sync_io(
                        environment_fingerprint,
                        snapshot.to_mapping(),
                    )
                    and prepared.context == context.to_mapping()
                    and prepared.candidates == _candidate_scope(candidates)
                    and set(requirements) <= set(prepared.requirements)
                ):
                    requirements = prepared.requirements
                else:
                    # Resolve from the activation backend's view before review.
                    prepared = None
            preferences_failed = (
                prepared.preferences_failed if prepared is not None else False
            )
            # Only a newly affected host root can justify another resolution.
            for attempt in range(
                len(candidates)
                + len(
                    _core_requirements(
                        snapshot.distributions,
                        snapshot.marker_environment,
                    ),
                )
                + 1,
            ):
                fingerprint, command = await run_sync_io(
                    self._prepare_resolution,
                    directory,
                    snapshot,
                    requirements,
                    binding.description.requirements_path,
                    context,
                    soft_preferences=soft_preferences,
                    prefer_installed=not preferences_failed,
                )
                if attempt == 0 and not await run_sync_io(
                    require_pip,
                    command[0],
                    isolated=True,
                ):
                    _refuse(
                        "DEPENDENCY_INSTALLER_UNAVAILABLE",
                        "pip is missing from the selected dependency environment.",
                    )
                if attempt == 0 and prepared is not None:
                    await run_sync_io(prepared.claim, directory / "wheels")
                else:
                    result = await self.loader._run_dependency_install_command(
                        command,
                        plugin_id,
                    )
                    if result.returncode:
                        preferences_failed = True
                        # Drop preferences, retaining host and immutable bounds.
                        command[command.index("--constraint") + 1] = str(
                            directory / "required-constraints.txt",
                        )
                        await run_sync_io(shutil.rmtree, directory / "wheels")
                        await run_sync_io((directory / "wheels").mkdir)
                        result = (
                            await self.loader._run_dependency_install_command(
                                command,
                                plugin_id,
                            )
                        )
                    if result.returncode:
                        _refuse(
                            "DEPENDENCY_CONFLICT",
                            "Plugin requirements cannot be resolved for the selected Python environment.",
                        )
                from .install_lock import environment_observation

                async with environment_observation(snapshot.dependency_sites):
                    changed, changes, inventory, payload = await run_sync_io(
                        self._prepare_payload,
                        directory,
                        snapshot,
                        requirements,
                        target,
                        context,
                        wheel_tags,
                    )
                expanded = await run_sync_io(
                    _resolution_requirements,
                    snapshot,
                    declared,
                    proposed=inventory,
                    changed=changed,
                )
                if set(expanded).issubset(requirements):
                    break
                requirements = tuple(sorted({*requirements, *expanded}))
                for name in ("wheels", "payload"):
                    path = directory / name
                    if await run_sync_io(path.exists):
                        await run_sync_io(shutil.rmtree, path)
            else:
                _refuse(
                    "DEPENDENCY_PLAN_UNVERIFIED",
                    "Core dependency resolution scope did not stabilize.",
                )
            consumers = await self._consumers(
                binding,
                snapshot,
                candidates=candidates,
                changes={name: inventory[name] for name in changed},
                payload_paths=payload,
                excluded_tokens=excluded_tokens,
            )
            from .dependency_transaction import imported_changes_async

            self._check_core(
                inventory,
                snapshot.marker_environment,
                snapshot.distributions,
                changes,
            )
            consumers = self._affected(
                consumers,
                {name: inventory[name] for name in changed},
            )
            requires_restart = (
                bool(await imported_changes_async(payload))
                or any(row.get("host_facts") for row in consumers)
                or (
                    any(old is not None for old in changed.values())
                    and any(
                        row.get("unknown")
                        or row.get("host_facts")
                        or (
                            row["origin"] == "host"
                            and any(
                                name in changed
                                and evidence.get("loaded_modules")
                                for name, evidence in row["environment"][
                                    "distributions"
                                ].items()
                            )
                        )
                        for row in consumers
                    )
                )
            )
            warnings = self._warnings(consumers, inventory, changed)
            warnings.extend(
                row["risk"] for row in candidates if row.get("risk")
            )
            runtime = getattr(self.loader.registry, "channel_runtime", None)
            runtime_data = None
            if runtime is not None:
                from dataclasses import asdict

                runtime_data = asdict(runtime)
                runtime_data = json.loads(
                    json.dumps(
                        runtime_data,
                        default=lambda value: (
                            list(value)
                            if isinstance(value, frozenset)
                            else str(value)
                        ),
                    ),
                )
            operation = {
                "id": operation_id,
                "policy_version": 3,
                "dependency_entry": entry,
                "plugin_id": plugin_id,
                "status": "needs_confirmation",
                "changes": changes,
                "affected_instances": [
                    {
                        key: consumer[key]
                        for key in (
                            "plugin_id",
                            "instance_id",
                            "generation",
                            "origin",
                            "active",
                        )
                    }
                    for consumer in {
                        (
                            row["plugin_id"],
                            row["instance_id"],
                            row["generation"],
                        ): row
                        for row in consumers
                        if row["origin"] != "host"
                    }.values()
                ],
                "requires_restart": requires_restart,
                "result": None,
                "message": "Review and apply the shared dependency upgrade to continue installation.",
                "error": None,
                "retryable": True,
                "instructions": warnings,
                "force": bool(force),
                "source_revision": revision,
                "environment": snapshot.to_mapping(),
                "environment_fingerprint": fingerprint,
                "consumers": consumers,
                "reviewed_usage": self._reviewed_usage(
                    consumers,
                    sites=snapshot.dependency_sites,
                    policy_version=3,
                    excluded_tokens=excluded_tokens,
                ),
                "proposed": inventory,
                "payload": payload,
                "capability": secrets.token_hex(32),
                "plugin_dirs": [
                    str(path.resolve()) for path in self.loader.plugin_dirs
                ],
                "runtime": runtime_data,
                "dependency_context": context.to_mapping(),
                "approved": False,
            }
            operation["reviewed_usage"]["consumer_scope"] = sorted(
                {row["plugin_id"] for row in consumers},
            )
            await run_sync_io(self._seal_operation, directory, operation)
            return self._public(operation)
        except BaseException as exc:
            await run_sync_io(shutil.rmtree, directory, ignore_errors=True)
            if (
                isinstance(exc, RuntimeError)
                and not isinstance(exc, SharedDependencyError)
                and str(exc).startswith("DEPENDENCY_")
            ):
                _refuse(str(exc).split(":", 1)[0], str(exc))
            raise

    async def apply(self, operation_id, wait_for_readers=False):
        from .dependency_transaction import apply_operation

        lock = self._locks.setdefault(operation_id, asyncio.Lock())
        if lock.locked():
            return await run_sync_io(self.status, operation_id)
        async with lock:
            return await apply_operation(self, operation_id, wait_for_readers)


def retain_maintenance_assets(directory, operation, runtime):
    """Recovery must remain executable before any online file can change."""
    candidates = [Path(__file__).resolve().parent]
    context = operation.get("dependency_context")
    if context is not None:
        candidates.append(Path(context["support_root"]) / "qwenpaw/plugins")
    if runtime is not None:
        candidates.append(Path(runtime["support_root"]) / "qwenpaw/plugins")
    names = (
        "dependency_worker.py",
        "dependency_transaction.py",
        "dependency_maintenance.py",
    )
    assets = next(
        (
            root
            for root in candidates
            if all(
                (root / name).is_file() and not (root / name).is_symlink()
                for name in names
            )
        ),
        None,
    )
    if assets is None:
        _refuse(
            "DEPENDENCY_INSTALLER_UNAVAILABLE",
            "Trusted offline maintenance assets are unavailable.",
        )
    worker = directory / "worker"
    worker.mkdir(exist_ok=True)
    for name in names:
        shutil.copy2(assets / name, worker / name)
    executable = (
        context["python_executable"]
        if context
        else (
            runtime["python_executable"]
            if bool(getattr(sys, "frozen", False)) and runtime is not None
            else sys.executable
        )
    )
    from .dependency_maintenance import state_root

    operation.update(
        dependency_state_dir=str(state_root()),
        continuation_python=os.path.abspath(sys.executable),
        worker_python=os.path.abspath(executable),
        support_root=str(assets.parents[1]),
    )
    if bool(getattr(sys, "frozen", False)):
        from .dependency_context import host_bundle_identity

        operation["host_bundle_identity"] = host_bundle_identity()
        operation["continuation_command"] = [
            os.path.abspath(sys.executable),
            "--internal-dependency-continue",
            str(directory.resolve()),
        ]


def run_native_continuation(directory, phase):
    """Authenticate a private frozen-host entry before desktop startup."""
    from .dependency_transaction import authenticate_plan
    from .dependency_maintenance import authorized, current_capability

    directory = Path(directory).resolve()
    operation = json.loads((directory / "operation.json").read_text())
    authenticate_plan(directory, operation)
    expected = [
        os.path.abspath(sys.executable),
        "--internal-dependency-continue",
        str(directory),
    ]
    if (
        phase not in {"0", "1"}
        or operation.get("continuation_command") != expected
        or not operation.get("approved")
        or current_capability()
        != operation["id"] + ":" + operation["capability"]
        or not all(authorized(site) for site in operation["payload"]["sites"])
    ):
        raise RuntimeError("DEPENDENCY_APPROVAL_REQUIRED")
    from .dependency_context import host_bundle_identity

    if host_bundle_identity() != operation.get("host_bundle_identity"):
        raise RuntimeError("DEPENDENCY_PLAN_STALE: desktop bundle changed.")
    asyncio.run(continue_operation(directory, preflight=phase == "1"))


def _launch_maintenance_worker(directory, operation):
    """Detach the retained worker so its parent can release the environment."""
    import subprocess

    script = directory / "worker" / "dependency_worker.py"
    command = [operation["worker_python"], "-I", "-B", "-S", str(script)]
    options = (
        {"start_new_session": True}
        if os.name != "nt"
        else {
            "creationflags": getattr(
                subprocess,
                "CREATE_NEW_PROCESS_GROUP",
                0,
            ),
        }
    )
    with (directory / "worker.log").open("ab") as log:
        # The worker waits for its parent to exit; waiting here would deadlock.
        return subprocess.Popen(  # pylint: disable=consider-using-with
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            **options,
        )


def schedule_maintenance(manager, directory, operation, *, loop=None):
    """Explicit apply persists approval before handing off to a fresh worker."""
    import shlex

    worker = directory / "worker"
    operation.update(
        status="waiting_restart",
        requires_restart=True,
        message="The backend must exit before this shared dependency upgrade can apply.",
        backend_pid=os.getpid(),
    )
    shutdown = getattr(manager.loader, "dependency_upgrade_shutdown", None)
    restart = getattr(manager.loader, "dependency_upgrade_restart", None)
    operation["restart"] = restart
    script = worker / "dependency_worker.py"
    command = [operation["worker_python"], "-I", "-B", "-S", str(script)]
    operation["instructions"] = [
        "Stop this backend and its channel processes through their service manager, "
        "and keep them stopped during maintenance. For Supervisor's app program: "
        "supervisorctl -c /path/to/supervisord.conf stop app "
        "(use your actual config and program name).",
        "Then run the retained worker: " + shlex.join(command),
        "The worker applies the retained plan and resumes installation. After success "
        "or confirmed safe rollback, restart through the original launcher or service "
        "manager. For Supervisor: supervisorctl -c /path/to/supervisord.conf start app.",
        "If DEPENDENCY_REPAIR_REQUIRED is reported, keep the backend stopped and "
        "recover using the same retained worker. Never edit operation.json or run "
        "pip outside the retained transaction.",
    ]
    manager._save(directory, operation)
    if shutdown is not None and restart is not None:
        process = _launch_maintenance_worker(directory, operation)
        operation["worker_pid"] = process.pid
        operation[
            "message"
        ] = "Restarting the backend to apply shared dependencies and resume installation."
        operation["instructions"] = []
        manager._save(directory, operation)
        if loop is None:
            asyncio.get_running_loop().call_later(0.25, shutdown)
        else:
            loop.call_soon_threadsafe(loop.call_later, 0.25, shutdown)


async def continue_operation(directory, *, preflight=False):
    """Fresh-process verification and offline source publication for a worker."""
    from .channel_adapter import ChannelRuntimeSettings
    from .loader import PluginLoader
    from .lifecycle import UnloadMode
    from .dependency_transaction import (
        environment_fingerprint,
        verify_payload,
        atomic_json,
        verify_providers,
    )

    directory = Path(directory).resolve()
    operation = json.loads((directory / "operation.json").read_text())
    from .dependency_transaction import authenticate_plan

    authenticate_plan(directory, operation)
    version = operation.get("policy_version", 1)
    if version not in (1, 2, 3) or (
        version < 3
        and not (
            operation.get("approved")
            or (directory / "journal.json").exists()
            or operation.get("worker_pid")
            or operation["status"]
            in {"waiting_restart", "applying", "repair_required"}
        )
    ):
        raise RuntimeError(
            "DEPENDENCY_PLAN_UNVERIFIED: unsupported continuation policy.",
        )
    runtime = operation["runtime"]
    if runtime is not None:
        runtime = dict(runtime)
        runtime["support_root"] = Path(runtime["support_root"])
        runtime["dependency_paths"] = tuple(
            Path(path) for path in runtime["dependency_paths"]
        )
        if runtime["dependency_install_target"]:
            runtime["dependency_install_target"] = Path(
                runtime["dependency_install_target"],
            )
        if runtime["selected_channels"] is not None:
            runtime["selected_channels"] = frozenset(
                runtime["selected_channels"],
            )
        runtime = ChannelRuntimeSettings(**runtime)
    loader = await PluginLoader.create(
        [Path(path) for path in operation["plugin_dirs"]],
        channel_runtime=runtime,
    )
    manager = DependencyUpgradeManager(loader)
    try:
        source = directory / "source"
        if (
            await run_sync_io(_source_hash, source)
            != operation["source_revision"]
        ):
            raise RuntimeError(
                "DEPENDENCY_PLAN_STALE: retained source changed.",
            )
        binding = await manager._binding(
            source,
            operation.get("dependency_entry"),
        )
        observed = await binding.backend.audit_dependencies(
            binding.description,
        )
        context = await manager._environment(binding, observed, operation)
        await run_sync_io(context.inspect_executor)
        if preflight:
            if (
                await run_sync_io(
                    environment_fingerprint,
                    observed.to_mapping(),
                )
                != operation["environment_fingerprint"]
            ):
                raise RuntimeError(
                    "DEPENDENCY_PLAN_STALE: environment changed after review.",
                )
            await run_sync_io(verify_payload, directory, operation)
            consumers = await manager._consumers(
                binding,
                observed,
                operation=operation,
            )
            manager._check_reviewed_usage(operation, consumers, offline=True)
            manager._check_core(
                operation["proposed"],
                observed.marker_environment,
                observed.distributions,
                operation["changes"],
            )
            return
        await run_sync_io(
            verify_providers,
            observed.distributions,
            operation["proposed"],
            operation["changes"],
        )
        manager._compatible(
            binding.description.requirements,
            observed.distributions,
            observed.marker_environment,
        )
        await loader.lifecycle.preflight_backend(
            binding,
            allow_install=False,
            probe=True,
        )
        record = await loader.install_plugin_files(
            source,
            force=operation["force"],
        )
        atomic_json(directory / "continuation.json", install_result(record))
    finally:
        reports = await loader.lifecycle.unload_all(UnloadMode.SHUTDOWN)
        if any(
            not report.clean or not report.quiescent or report.needs_restart
            for report in reports
        ):
            raise RuntimeError(
                "DEPENDENCY_REPAIR_REQUIRED: continuation child cleanup failed.",
            )
