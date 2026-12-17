# -*- coding: utf-8 -*-
"""Select workspace storage through the existing plugin extension registry."""

from __future__ import annotations

import json
import inspect
from copy import deepcopy
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from threading import Condition, RLock
from typing import Any

from ...config.config import SessionStorageConfig
from ...exceptions import ConfigurationException
from ...plugins.session_storage import (
    SESSION_STORAGE,
    SESSION_STORAGE_API_VERSION,
    SessionStorageContext,
)
from .storage_contracts import (
    SelectedSessionStorage,
    SessionStorage,
    SessionStorageError,
)
from .transcript_catalog import TranscriptCatalog


def storage_config(workspace_dir: str | Path) -> SessionStorageConfig:
    """Read selection without loading a plugin or creating any storage."""
    return storage_config_from_file(Path(workspace_dir) / "agent.json")


def storage_config_from_file(path: Path) -> SessionStorageConfig:
    """Read a live or staged agent config without exposing provider secrets."""
    try:
        raw = json.loads(path.read_bytes())
        if not isinstance(raw, dict):
            raise ValueError("Agent configuration must be an object")
        return SessionStorageConfig.model_validate(
            raw.get("session_storage", {}),
        )
    except FileNotFoundError:
        return SessionStorageConfig()
    except (OSError, ValueError, TypeError):
        # Parser and validation errors can include credentials from options.
        raise ConfigurationException(
            f"Invalid session storage configuration in {path}",
        ) from None


def _provider(config: SessionStorageConfig):
    from ...plugins.registry import PluginRegistry

    plugin_id, provider_id = config.backend.split("/", 1)
    for reference in PluginRegistry().get_extensions(
        SESSION_STORAGE,
        plugin_id=plugin_id,
    ):
        if reference.id == provider_id:
            return reference
    raise ConfigurationException(
        f"Session storage provider '{config.backend}' is not available. "
        "Install and enable its plugin, then restart QwenPaw.",
    )


async def prepare_storage(config: SessionStorageConfig) -> None:
    """Admit selected dependencies on the event loop before construction."""
    if config.backend != "sqlite":
        await _provider(config).admit()


class PluginSessionStorage:
    """Keep the provider owned until its independent connections close."""

    def __init__(self, backend, config, reference, workspace_dir, registry):
        self._backend = backend
        self._selection = config.model_copy(deep=True)
        self.owner_plugin_id = reference.plugin_id
        self.workspace_dir = Path(workspace_dir).resolve()
        self._registry = registry
        self._close_lock = RLock()
        self._condition = Condition()
        self._active = 0
        self._closing = False
        self._closed = False
        self.initialization_failed = False

    def __getattr__(self, name: str) -> Any:
        method = getattr(self._backend, name)
        if not callable(method):
            return method

        @wraps(method)
        def invoke(*args, **kwargs):
            with self._borrow():
                return method(*args, **kwargs)

        return invoke

    @contextmanager
    def _borrow(self):
        """Keep storage and its plugin alive for an admitted operation."""
        with self._condition:
            if self._closing:
                raise SessionStorageError("Session storage is shutting down")
            self._active += 1
        try:
            yield
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()

    @contextmanager
    def recording_lease(self, **identity):
        """A returned context manager owns its borrow through exit, across threads."""
        with self._borrow():
            with self._backend.recording_lease(**identity):
                yield

    @property
    def selection(self) -> SessionStorageConfig:
        """Return the host-owned selection, isolated from caller mutation."""
        return self._selection.model_copy(deep=True)

    def close(self) -> None:
        """Retain ownership on failure so shutdown/unload can be retried."""
        with self._close_lock:
            if not self._closed:
                with self._condition:
                    self._closing = True
                    while self._active:
                        self._condition.wait()
                result = self._backend.close()
                if inspect.isawaitable(result):
                    if inspect.iscoroutine(result):
                        result.close()
                    raise TypeError(
                        "Session storage close must be synchronous",
                    )
                if result is False:
                    raise RuntimeError("Session storage did not close cleanly")
                self._closed = True
                self._registry.session_storages.pop(id(self), None)


def create_transcript_catalog(
    workspace_dir: str | Path,
    *,
    recover_orphaned_turns: bool = True,
    recover_on_open: bool = True,
    config: SessionStorageConfig | None = None,
) -> SelectedSessionStorage:
    """Create an owned instance; never fall back from a selected provider."""
    selected = config if config is not None else storage_config(workspace_dir)
    if selected.backend == "sqlite":
        catalog = TranscriptCatalog(
            workspace_dir,
            recover_orphaned_turns=recover_orphaned_turns,
            recover_on_open=recover_on_open,
        )
        return catalog

    from jsonschema import Draft202012Validator, ValidationError
    from ...plugins.registry import PluginRegistry

    reference = _provider(selected)
    with reference.sync_invocation() as spec:
        if (
            type(spec.api_version) is not int
            or spec.api_version != SESSION_STORAGE_API_VERSION
        ):
            raise ConfigurationException(
                f"Session storage '{selected.backend}' requires an unsupported "
                "API version; this host supports version 1",
            )
        Draft202012Validator.check_schema(spec.config_schema)
        try:
            Draft202012Validator(spec.config_schema).validate(selected.options)
        except ValidationError:
            # ValidationError includes the rejected value, possibly a secret.
            raise ConfigurationException(
                f"Invalid options for session storage '{selected.backend}'",
            ) from None
        backend = spec.create(
            SessionStorageContext(
                workspace_dir=Path(workspace_dir),
                options=deepcopy(selected.options),
                recover_orphaned_turns=recover_orphaned_turns,
                recover_on_open=recover_on_open,
            ),
        )
        required = {
            name: method
            for contract in SessionStorage.__mro__
            for name, method in vars(contract).items()
            if not name.startswith("_") and callable(method)
        }
        missing = []
        for name, stub in required.items():
            method = getattr(backend, name, None)
            if (
                not callable(method)
                or inspect.iscoroutinefunction(method)
                or getattr(method, "__func__", method) is stub
            ):
                missing.append(name)
        registry = PluginRegistry()
        managed = PluginSessionStorage(
            backend,
            selected,
            reference,
            workspace_dir,
            registry,
        )
        registry.session_storages[id(managed)] = managed
        if missing:
            # Validation also owns cleanup: a failed close must retain the
            # instance and prevent unloading its provider, just like shutdown.
            managed.initialization_failed = True
            managed.close()
            raise ConfigurationException(
                f"Session storage '{selected.backend}' has an incomplete API: "
                + ", ".join(sorted(missing)),
            )
        return managed


def live_session_storage(
    workspace_dir: str | Path,
) -> SelectedSessionStorage | None:
    """Resolve active ownership without opening a second writer."""
    from ...plugins.registry import PluginRegistry

    path = Path(workspace_dir).resolve()
    for workspace in PluginRegistry().projector.workspaces():
        if Path(workspace.workspace_dir).resolve() == path:
            store = getattr(workspace, "transcript_store", None)
            if store is not None:
                return store
    return None


def open_secondary_storage(
    workspace_dir: str | Path,
) -> tuple[SessionStorage, bool]:
    """Borrow live storage, or own a non-recovering SQLite fallback.

    Plugin instances are constructed only by workspace startup after dependency
    admission. A secondary consumer must never start another plugin writer.
    The boolean tells the caller whether it must close the returned instance.
    """
    live = live_session_storage(workspace_dir)
    if live is not None:
        return live, False
    selection = storage_config(workspace_dir)
    if selection.backend != "sqlite":
        raise ConfigurationException(
            "Start the workspace before accessing plugin session storage",
        )
    return (
        create_transcript_catalog(
            workspace_dir,
            config=selection,
            recover_orphaned_turns=False,
            recover_on_open=False,
        ),
        True,
    )


def resolve_recall_path(workspace_dir: str | Path, **identity) -> Path | None:
    """Route local Recall projection access through the selected backend."""
    live = live_session_storage(workspace_dir)
    if live is not None:
        return live.recall_path(**identity)
    if storage_config(workspace_dir).backend == "sqlite":
        from .transcript_catalog import resolve_session_database_path

        return resolve_session_database_path(workspace_dir, **identity)
    raise ConfigurationException(
        "Plugin session storage must be running before accessing Recall",
    )


def register_storage_id(
    workspace_dir: str | Path,
    *,
    storage_id: str,
    **identity,
) -> str:
    """Bind plugin storage before the host publishes a new chat record."""
    live = live_session_storage(workspace_dir)
    if live is not None and live.selection.backend != "sqlite":
        return live.register_session(storage_id=storage_id, **identity)
    # Preserve SQLite's lazy materialization, including legacy migration before
    # the first recording. Plugin storage cannot be registered offline.
    return resolve_storage_id(workspace_dir, **identity) or storage_id


def resolve_storage_id(workspace_dir: str | Path, **identity) -> str | None:
    """Resolve durable identity without assuming it is a database filename."""
    live = live_session_storage(workspace_dir)
    if live is not None:
        try:
            return live.storage_id_for(**identity)
        except KeyError:
            return None
    if storage_config(workspace_dir).backend != "sqlite":
        raise ConfigurationException("Plugin session storage is not running")
    path = resolve_recall_path(workspace_dir, **identity)
    return path.stem if path is not None else None
