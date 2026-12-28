# -*- coding: utf-8 -*-
"""Keep environment bootstrap independent of the backup and chat services."""
from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._ops.storage import (
        delete_backups,
        export_backup,
        get_backup,
        import_backup,
        list_backups,
    )
    from .manager import BackupManager, BackupOperationConflict
    from .orchestration import execute_restore

__all__ = [
    "BackupManager",
    "BackupOperationConflict",
    "list_backups",
    "get_backup",
    "delete_backups",
    "export_backup",
    "import_backup",
    "execute_restore",
]


def __getattr__(name: str):
    if name not in __all__:
        raise AttributeError(name)
    if name in (f"BackupManager", f"BackupOperationConflict"):
        module = f".manager"
    elif name == f"execute_restore":
        module = f".orchestration"
    else:
        module = f"._ops.storage"
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
