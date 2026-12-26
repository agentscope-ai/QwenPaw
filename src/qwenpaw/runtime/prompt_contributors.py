# -*- coding: utf-8 -*-
"""Built-in :class:`PromptContributor` implementations.

Each contributor is responsible for one fragment of the system prompt.
``build_default_prompt_manager`` assembles a :class:`PromptManager`
pre-loaded with the built-in contributors, ready for ``build_sync(ctx)``.

Contributors read configuration from ``ctx.extras``:

* ``workspace_dir`` — from ``ctx.workspace_dir``
* ``agent_id``      — from ``ctx.agent_id``
* ``language``      — ``ctx.extras["language"]`` (default ``"zh"``)
* ``heartbeat_enabled`` — ``ctx.extras.get("heartbeat_enabled", False)``
* ``env_context``       — ``ctx.extras.get("env_context")``
* ``agent_config``      — ``ctx.extras.get("agent_config")``
* ``driver_prompt_hints`` — ``ctx.extras.get("driver_prompt_hints", [])``
* ``direct_tool_names`` — tools available for direct calls this turn
* ``preloaded_skills`` — successfully preloaded AgentScope Skills
"""

from __future__ import annotations


import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..utils.io_utils import run_sync_io
from .prompt_manager import PromptManager, SyncPromptContributor
from .protected_prompt import PROTECTED_EXECUTION_CONTRACT_PROMPT

if TYPE_CHECKING:
    from .hooks import HookContext

logger = logging.getLogger(__name__)

DEFAULT_SYSTEM_PROMPT_FILES = ("AGENTS.md", "SOUL.md", "PROFILE.md")

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_HEARTBEAT_PATTERN = re.compile(
    r"<!-- heartbeat:start -->.*?<!-- heartbeat:end -->",
    re.DOTALL,
)
_MEMORY_PATTERN = re.compile(
    r"<!-- memory:start -->.*?<!-- memory:end -->",
    re.DOTALL,
)


def _read_prompt_file(workspace_dir: Path, filename: str) -> str | None:
    """Read a markdown file from *workspace_dir* / *filename*.

    If the file starts with a ``---``-delimited YAML frontmatter block,
    that block is stripped and only the body content is returned.
    Returns ``None`` when the file does not exist or is empty after
    stripping.
    """
    try:
        workspace_root = workspace_dir.resolve()
        path = (workspace_root / filename).resolve()
        if path == workspace_root or not path.is_relative_to(workspace_root):
            logger.warning(
                "Prompt file %s resolves outside workspace, skipping",
                filename,
            )
            return None
        if not path.is_file():
            return None

        from ..agents.utils.file_handling import (
            decode_text_bytes_with_encoding_fallback,
        )
        from ..utils.file_snapshot_cache import get_file_snapshot_cache

        snapshot = get_file_snapshot_cache().get_bytes(path)
        content = decode_text_bytes_with_encoding_fallback(
            snapshot.data,
            file_name=path.name,
        ).strip()
        if content.startswith("---"):
            parts = content.split("---", 2)
            if len(parts) >= 3:
                content = parts[2].strip()
        return content or None
    except Exception:
        logger.warning("Failed to read %s, skipping", filename)
        return None


def _system_prompt_files(ctx: "HookContext") -> list[str]:
    """Return prompt files configured for the current agent.

    ``None`` means the profile predates the field, so use the historical
    defaults. An empty list is meaningful and disables workspace prompt files.
    """
    extras = getattr(ctx, "extras", {}) or {}
    agent_config = extras.get("agent_config")
    if agent_config is None:
        return list(DEFAULT_SYSTEM_PROMPT_FILES)
    files = getattr(agent_config, "system_prompt_files", None)
    if files is None:
        return list(DEFAULT_SYSTEM_PROMPT_FILES)
    return [str(filename) for filename in files]


def _process_heartbeat_section(content: str, enabled: bool) -> str:
    if "<!-- heartbeat:start -->" not in content:
        return content
    if enabled:
        content = content.replace("<!-- heartbeat:start -->", "")
        content = content.replace("<!-- heartbeat:end -->", "")
        return content.strip()
    return _HEARTBEAT_PATTERN.sub("", content).strip()


def _process_memory_section(
    content: str,
    memory_manager: Any | None,
) -> str:
    if "<!-- memory:start -->" in content:
        content = _MEMORY_PATTERN.sub("", content).strip()
    memory_section = ""
    if memory_manager is not None:
        memory_section = memory_manager.get_memory_prompt()
    if content and memory_section:
        return (content + "\n\n" + memory_section).strip()
    return (content or memory_section).strip()


# ---------------------------------------------------------------------------
# Contributors
# ---------------------------------------------------------------------------


class ProtectedExecutionContractContributor(SyncPromptContributor):
    """Inject the protected execution and authorization contract."""

    name = "protected_execution_contract"
    priority = 5

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        return PROTECTED_EXECUTION_CONTRACT_PROMPT


class AgentsMdContributor(SyncPromptContributor):
    """Load ``AGENTS.md`` with heartbeat / memory section processing."""

    name = "agents_md"
    priority = 10

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        wd = getattr(ctx, "workspace_dir", None)
        if not wd:
            return None
        content = _read_prompt_file(Path(wd), "AGENTS.md")
        if not content:
            return None
        extras = getattr(ctx, "extras", {}) or {}
        heartbeat_enabled = extras.get("heartbeat_enabled", False)
        try:
            content = _process_heartbeat_section(content, heartbeat_enabled)
        except Exception as e:
            logger.warning("Failed to process heartbeat: %s", e)
        memory_manager = extras.get("memory_manager")
        try:
            content = _process_memory_section(
                content,
                memory_manager,
            )
        except Exception as e:
            logger.warning("Failed to process memory section: %s", e)
        if not content:
            return None
        return f"# AGENTS.md\n\n{content}"


class SoulMdContributor(SyncPromptContributor):
    """Load ``SOUL.md``."""

    name = "soul_md"
    priority = 20

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        wd = getattr(ctx, "workspace_dir", None)
        if not wd:
            return None
        content = _read_prompt_file(Path(wd), "SOUL.md")
        if not content:
            return None
        return f"# SOUL.md\n\n{content}"


class ProfileMdContributor(SyncPromptContributor):
    """Load ``PROFILE.md``."""

    name = "profile_md"
    priority = 30

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        wd = getattr(ctx, "workspace_dir", None)
        if not wd:
            return None
        content = _read_prompt_file(Path(wd), "PROFILE.md")
        if not content:
            return None
        return f"# PROFILE.md\n\n{content}"


class WorkspacePromptFilesContributor(SyncPromptContributor):
    """Load configured workspace markdown files in UI-configured order."""

    name = "workspace_prompt_files"
    priority = 10

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        wd = getattr(ctx, "workspace_dir", None)
        if not wd:
            return None

        workspace_dir = Path(wd)
        extras = getattr(ctx, "extras", {}) or {}
        parts: list[str] = []
        for filename in _system_prompt_files(ctx):
            content = _read_prompt_file(workspace_dir, filename)
            if not content:
                continue
            if filename == "AGENTS.md":
                content = self._process_agents_md(content, extras)
            if not content:
                continue
            parts.append(f"# {filename}\n\n{content}")
        return "\n\n".join(parts) or None

    @staticmethod
    def _process_agents_md(content: str, extras: dict[str, Any]) -> str:
        heartbeat_enabled = extras.get("heartbeat_enabled", False)
        try:
            content = _process_heartbeat_section(content, heartbeat_enabled)
        except Exception as e:
            logger.warning("Failed to process heartbeat: %s", e)
        memory_manager = extras.get("memory_manager")
        try:
            content = _process_memory_section(
                content,
                memory_manager,
            )
        except Exception as e:
            logger.warning("Failed to process memory section: %s", e)
        return content


class MultimodalHintContributor(SyncPromptContributor):
    """Inject multimodal capability awareness hint."""

    name = "multimodal_hint"
    priority = 80

    async def contribute(self, ctx: "HookContext") -> str | None:
        """Resolve potentially remote model metadata outside the event loop."""
        return await run_sync_io(self.contribute_sync, ctx)

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        from ..agents.prompt import build_multimodal_hint

        extras = getattr(ctx, "extras", None) or {}
        hint = build_multimodal_hint(
            extras.get("agent_config"),
            model_info=extras.get(f"active_model_info"),
        )
        return hint or None


_DIRECTORY_CONTEXT_TEMPLATE = """\
### Directories

{project_dirs_block}
Agent workspace: {workspace_dir}

Relative file paths and shell commands resolve from the **primary
project directory** — `read_file("src/main.py")` and a bare `pytest`
both act on it, so you do not need to pass absolute paths or an
explicit `cwd` for ordinary work there.{extra_dirs_guidance}

The agent workspace holds internal QwenPaw state (config, memory,
sessions, skills). Do not read or write there unless the user asks.
"""

_EXTRA_DIRS_GUIDANCE = """
Other project directories are listed above. They are fully accessible,
but only by ABSOLUTE path — relative paths never resolve there. When
running shell commands in one, pass its path as the working directory."""

_DIRECTORY_CONTEXT_MISSING_SUFFIX = """\
WARNING: the configured primary project directory does not currently
exist. Tell the user instead of writing files to a different location.
"""


def _format_project_dirs_block(entries: list[tuple]) -> str:
    """Render the numbered directory list with a primary marker.

    ``entries`` is ``[(path, label, is_missing), ...]``, primary first.
    """
    if len(entries) == 1:
        path, label, _missing = entries[0]
        suffix = f" — {label}" if label else ""
        return f"Project directory (primary): {path}{suffix}"

    lines = ["Project directories:"]
    for index, (path, label, missing) in enumerate(entries, start=1):
        marker = " (primary)" if index == 1 else ""
        note = f" — {label}" if label else ""
        missing_note = " [MISSING]" if missing else ""
        lines.append(f"{index}. {path}{marker}{note}{missing_note}")
    return "\n".join(lines)


class DirectoryContextContributor(SyncPromptContributor):
    """State the project dirs and agent workspace, in every mode.

    Project directories are not a Coding Mode concept — normal chats
    resolve relative paths the same way — so this block is unconditional
    rather than gated on a mode being active.
    """

    name = "directory_context"
    priority = 84

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        from ..config.context import (
            get_current_project_dir,
            get_current_project_dir_source,
            get_current_project_dirs,
        )

        workspace_dir = getattr(ctx, "workspace_dir", None)
        project_dir = get_current_project_dir()
        dirs = get_current_project_dirs() or ()
        if project_dir is None:
            # Direct builder calls (tests, harnesses) skip the hook;
            # fall back to the stamped config so the prompt still
            # agrees with where the tools operate.
            extras = getattr(ctx, "extras", {}) or {}
            agent_config = extras.get("agent_config")
            fallback = getattr(agent_config, "project_dir", None)
            if fallback:
                project_dir = fallback
        if project_dir is None:
            project_dir = workspace_dir
        if project_dir is None:
            return None

        # When no project was ever configured the two paths are
        # identical; printing the same path twice under two labels
        # invites the model to treat internal state as project content.
        if workspace_dir is not None and str(project_dir) == str(
            workspace_dir,
        ):
            return (
                "### Directories\n\n"
                f"Working directory: {project_dir}\n\n"
                "Relative file paths and shell commands resolve from "
                "here. This directory also holds internal QwenPaw state "
                "(config, memory, sessions, skills); leave those files "
                "alone unless the user asks about them.\n"
            )

        entries = [
            (str(entry.path), entry.label, not entry.exists) for entry in dirs
        ]
        if not entries:
            entries = [(str(project_dir), None, False)]
        block = _DIRECTORY_CONTEXT_TEMPLATE.format(
            project_dirs_block=_format_project_dirs_block(entries),
            workspace_dir=workspace_dir or "(unknown)",
            extra_dirs_guidance=(
                _EXTRA_DIRS_GUIDANCE if len(entries) > 1 else ""
            ),
        )
        if get_current_project_dir_source() != "workspace_fallback" and not (
            Path(project_dir).is_dir()
        ):
            block = f"{block}\n{_DIRECTORY_CONTEXT_MISSING_SUFFIX}"
        return block


class CodingModeContributor(SyncPromptContributor):
    """Inject Code Mode orchestration guidance when enabled.

    Only code-specific guidance lives here. The project/workspace paths
    themselves come from :class:`DirectoryContextContributor`, which
    runs for every mode.
    """

    name = "coding_mode"
    priority = 85

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        extras = getattr(ctx, "extras", {}) or {}
        agent_config = extras.get("agent_config")
        if agent_config is None:
            return None
        cm = getattr(agent_config, "coding_mode", None)
        if not cm or not getattr(cm, "enabled", False):
            return None
        from ..modes.coding.prompt import CODING_GUIDELINES

        return CODING_GUIDELINES


class ScrollContextContributor(SyncPromptContributor):
    """Inject memory/recall guidance when the scroll context strategy is on."""

    name = "scroll_context"
    priority = 86

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        extras = getattr(ctx, "extras", {}) or {}
        agent_config = extras.get("agent_config")
        if agent_config is None:
            return None
        try:
            strategy = agent_config.running.light_context_config.strategy
        except Exception:
            return None
        if strategy != "scroll":
            return None
        from ..agents.context.scroll.prompt import build_scroll_system_prompt

        language = getattr(agent_config, "language", "en")
        return build_scroll_system_prompt(language)


class ConsoleFileDeliveryContributor(SyncPromptContributor):
    """Explain how to surface a requested shell edit in a direct chat."""

    name = "console_file_delivery"
    priority = 89

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        request = getattr(ctx, "request", None)
        if getattr(request, "channel", None) != "console":
            return None
        # Other agents, PawApps and scheduled jobs also use the Console
        # transport. The hint applies only to direct Console chat.
        raw_origin = getattr(request, "request_context", None)
        origin = {} if raw_origin is None else raw_origin
        if (
            not isinstance(origin, dict)
            or origin.get("_spawn_subagent")
            or origin.get("root_agent_id")
            or "app_id" in origin
            or origin.get("source") not in (None, "chat")
        ):
            return None
        session_id = getattr(request, "session_id", None)
        if isinstance(session_id, str) and session_id.startswith("pawapp:"):
            return None
        root_agent_id = getattr(request, "root_agent_id", None)
        if (
            root_agent_id not in (None, "")
            and root_agent_id != getattr(ctx, "agent_id", None)
        ):
            return None
        for meta in (
            getattr(request, "channel_meta", None),
            origin.get("channel_meta"),
        ):
            if meta is not None and (
                not isinstance(meta, dict) or meta.get("is_group")
            ):
                return None
        extras = getattr(ctx, "extras", None)
        if not isinstance(extras, dict):
            return None
        tools = extras.get("direct_tool_names", ())
        required_tools = {"execute_shell_command", "send_file_to_user"}
        if (
            not isinstance(tools, (list, tuple, set, frozenset))
            or not all(isinstance(tool, str) for tool in tools)
            or not required_tools.issubset(tools)
        ):
            return None
        return (
            "### Console file cards\n\n"
            "Shell commands alone produce no file cards. Only if the user "
            "explicitly asks to see or receive the updated file in this chat "
            "and you verified that `execute_shell_command` changed that exact "
            "file, announce the send, follow all approval requirements and "
            "call `send_file_to_user` directly once with its verified path. "
            "Skip this fallback for checks alone, failed edits, temporary or "
            "internal files, or ambiguous paths (%, #, ?, surrounding spaces). "
            "Do not resend a file already shown by a successful write, edit, "
            "append, reported batch step or send in this reply."
        )


class EnvContextContributor(SyncPromptContributor):
    """Append the environment context block (time / session / OS)."""

    name = "env_context"
    priority = 90

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        extras = getattr(ctx, "extras", {}) or {}
        return extras.get("env_context") or None


class DriverPolicyHintContributor(SyncPromptContributor):
    """Append request-time Driver policy guidance when tools are exposed."""

    name = "driver_policy_hint"
    priority = 88

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        extras = getattr(ctx, "extras", {}) or {}
        hints = extras.get("driver_prompt_hints") or []
        rendered = "\n\n".join(str(hint) for hint in hints if hint)
        return rendered or None


class PreloadedSkillsContributor(SyncPromptContributor):
    """Add successfully preloaded Skill instructions to the system prompt."""

    name = "preloaded_skills"
    priority = 95

    def contribute_sync(self, ctx: "HookContext") -> str | None:
        extras = getattr(ctx, "extras", {}) or {}
        skills = extras.get("preloaded_skills") or []
        if not skills:
            return None

        parts = [
            "<preloaded-skills>",
            (
                "The following Skills are already loaded. Follow their "
                "instructions directly when relevant, and do not load them "
                "again with the Skill Viewer."
            ),
        ]
        for skill in skills:
            parts.extend(
                [
                    "",
                    "<skill>",
                    f"<name>{skill.name}</name>",
                    f"<description>{skill.description}</description>",
                    f"<dir>{skill.dir}</dir>",
                    "",
                    skill.markdown,
                    "</skill>",
                ],
            )
        parts.append("</preloaded-skills>")
        return "\n".join(parts)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

_ALL_CONTRIBUTORS = (
    ProtectedExecutionContractContributor,
    WorkspacePromptFilesContributor,
    MultimodalHintContributor,
    DirectoryContextContributor,
    CodingModeContributor,
    ScrollContextContributor,
    DriverPolicyHintContributor,
    ConsoleFileDeliveryContributor,
    EnvContextContributor,
    PreloadedSkillsContributor,
)


def build_default_prompt_manager() -> PromptManager:
    """Create a :class:`PromptManager` with all built-in contributors."""
    pm = PromptManager()
    for cls in _ALL_CONTRIBUTORS:
        pm.register(cls())
    return pm


__all__ = [
    "ProtectedExecutionContractContributor",
    "AgentsMdContributor",
    "SoulMdContributor",
    "ProfileMdContributor",
    "WorkspacePromptFilesContributor",
    "MultimodalHintContributor",
    "DirectoryContextContributor",
    "CodingModeContributor",
    "ScrollContextContributor",
    "DriverPolicyHintContributor",
    "ConsoleFileDeliveryContributor",
    "EnvContextContributor",
    "PreloadedSkillsContributor",
    "build_default_prompt_manager",
]
