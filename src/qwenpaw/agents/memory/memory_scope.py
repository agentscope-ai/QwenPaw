# -*- coding: utf-8 -*-
"""Agent ownership checks for ReMe memory retrieval.

ReMe indexes whatever sits below its configured directories and returns every
match when a search carries no filter; it has no notion of an owner. The only
thing separating two agents' memories is therefore that their directories do
not overlap. This module verifies that assumption instead of trusting it.
"""

from dataclasses import dataclass
from functools import lru_cache
import json
import logging
import os
from pathlib import Path

from pydantic import ValidationError

from ...config import load_config
from ...config.config import ReMeLightMemoryConfig

logger = logging.getLogger(__name__)

# ``resource_dir`` is absent on purpose: it holds external assets, is not
# indexed, and may legitimately be one library used by several agents.
_MEMORY_DIR_FIELDS = (
    "metadata_dir",
    "daily_dir",
    "digest_dir",
    "session_dir",
    "mem_session_dir",
)

# Jobs that return no stored memory. Everything else, including any job added
# later, needs an exclusive scope.
SCOPE_EXEMPT_JOBS = frozenset(
    {
        # Blocking this one would lose the conversation being recorded.
        "auto_memory",
        "daily_paper",
        "auto_fin",
        "reindex",
        "status",
        "version",
    },
)


class MemoryScopeError(RuntimeError):
    """An agent's memory directories overlap those of another agent.

    The message can reach models and chat users, so it does not name the other
    agents. Trusted callers can read them from ``agent_ids``.
    """

    def __init__(self, agent_ids: list[str]) -> None:
        super().__init__(
            "Memory retrieval is disabled because this agent shares its "
            "memory directories with another agent. Give each agent its own "
            "workspace, or set allow_shared_memory on every agent involved.",
        )
        self.agent_ids = agent_ids


@dataclass(frozen=True)
class _MemoryScope:
    roots: tuple[Path, ...]
    allow_shared: bool

    def overlaps(self, other: "_MemoryScope") -> bool:
        return any(
            mine.is_relative_to(theirs) or theirs.is_relative_to(mine)
            for mine in self.roots
            for theirs in other.roots
        )


@lru_cache(maxsize=256)
def _parse_memory_config(
    path: str,
    _mtime_ns: int,
    _size: int,
) -> ReMeLightMemoryConfig:
    """Parse the memory section of one ``agent.json`` revision."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    section = (data.get("running") or {}).get("reme_light_memory_config")
    return ReMeLightMemoryConfig.model_validate(section or {})


def _load_scope(workspace_dir: str | Path) -> _MemoryScope:
    """Resolve the memory directories used by one workspace.

    ``load_agent_config`` is avoided because it creates and migrates files,
    which must not happen to other agents as a side effect of a search. An
    unreadable profile is assumed to use the default directories.
    """
    workspace = Path(workspace_dir).expanduser()
    config_path = workspace / "agent.json"
    try:
        stat = config_path.stat()
        config = _parse_memory_config(
            str(config_path),
            stat.st_mtime_ns,
            stat.st_size,
        )
    except FileNotFoundError:
        config = ReMeLightMemoryConfig()
    except (OSError, ValueError, AttributeError, ValidationError) as exc:
        logger.warning(
            "Assuming default memory directories; cannot read %s: %s",
            config_path,
            type(exc).__name__,
        )
        config = ReMeLightMemoryConfig()

    roots = []
    for name in _MEMORY_DIR_FIELDS:
        # ReMe also falls back to the default for an empty directory name.
        value = (
            getattr(config, name)
            or ReMeLightMemoryConfig.model_fields[name].default
        )
        # realpath sees through symlinks, normcase through Windows casing.
        resolved = os.path.realpath(workspace / value)
        roots.append(Path(os.path.normcase(resolved)))
    return _MemoryScope(tuple(roots), config.allow_shared_memory)


def require_exclusive_memory_scope(
    agent_id: str,
    workspace_dir: str | Path,
) -> None:
    """Raise unless only ``agent_id`` can own the memory in its directories.

    Reads the live configuration, so a conflict clears as soon as it is fixed.
    Disabled agents count too: their memories are still theirs. Performs
    blocking file I/O.

    Raises:
        MemoryScopeError: The directories overlap another agent's and the two
            agents have not both opted in to sharing.
    """
    own = _load_scope(workspace_dir)
    conflicts = []
    for other_id, ref in load_config().agents.profiles.items():
        if other_id == agent_id:
            continue
        other = _load_scope(ref.workspace_dir)
        if own.allow_shared and other.allow_shared:
            continue
        if own.overlaps(other):
            conflicts.append(other_id)
    if conflicts:
        logger.warning(
            "Memory retrieval blocked: agent '%s' shares memory directories "
            "with %s",
            agent_id,
            conflicts,
        )
        raise MemoryScopeError(conflicts)
