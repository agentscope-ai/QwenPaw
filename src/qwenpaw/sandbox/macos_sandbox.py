# -*- coding: utf-8 -*-
"""macOS Seatbelt sandbox implementation.

Uses ``sandbox-exec`` (the Seatbelt profile language) to construct a
deny-default filesystem + network policy for command isolation.

Architecture:
    - Parent process compiles a Seatbelt ``.sb`` profile from
      ``SandboxConfig``.
    - ``sandbox-exec -p '<profile>' <shell> -c '<cmd>'`` enforces the
      policy in-kernel while exec'ing the user command.
    - The parent waits for completion and captures stdout/stderr.

Reference:
    https://developer.apple.com/library/archive/documentation/Security/Conceptual/SeatBeltBook/SeatBeltBook.html
"""

from __future__ import annotations

import asyncio
from collections import deque
import logging
import os
import posixpath
import re
import time
from typing import Optional

from ..utils.shell_resources import communicate_shell_process

from .config import (
    ExecutionResult,
    NETWORK_DOMAIN_HINT,
    is_volume_root,
    network_allow_is_absolute,
)
from .local_sandbox import LocalSandbox

logger = logging.getLogger(__name__)

# Seatbelt violation patterns. Substring matching against generic words
# like ``"deny"`` or ``"sandbox"`` is far too lossy — application logs
# routinely contain those tokens and would be mis-flagged as sandbox
# violations. Match the actual diagnostic shapes emitted by
# ``sandbox-exec`` / the Seatbelt kernel:
#   - ``deny(1) file-read-data ...``  / ``deny(1) network-outbound ...``
#   - ``Sandbox: <bin>(<pid>) deny(1) ...``
#   - ``sandbox-exec: <error message>``
#   - ``Operation not permitted`` (full phrase, case-insensitive)
# TODO: this remains a heuristic. A robust solution would be to read
#   structured violation events via Endpoint Security or an audit log
#   stream rather than scraping stderr.
_SEATBELT_VIOLATION_RE = re.compile(
    r"\bdeny\(\d+\)"  # `deny(1)`, `deny(2)` ...
    r"|^Sandbox:\s"  # macOS kernel violation line prefix
    r"|^sandbox-exec:\s"  # sandbox-exec error prefix
    r"|\bOperation not permitted\b",
    re.IGNORECASE | re.MULTILINE,
)


# The only platform_hints key the Seatbelt profile compiler reads. Anything
# else -- including a typo of this one -- is dropped, so it must not be
# covered by a blanket "platform_hints enforced" claim.
_SUPPORTED_HINT_KEYS = frozenset({"seatbelt_extra_rules"})

# Maximum symlink dereferences per deny_path walk (matches POSIX MAXSYMLINKS
# bounds to prevent infinite loops on circular symlinks).
_MAX_SYMLINK_HOPS = 40


class MacOSSandbox(LocalSandbox):
    """macOS sandbox using sandbox-exec (Seatbelt profiles).

    deny-default whitelist model:
      - Basic system paths are read-only (/System, /usr/lib, /usr/share,
        /Library, /dev)
      - workspace_dir is read-write
      - Paths declared in mounts are ro/rw based on ``writable``
      - Network access is governed by ``network_allow``
      - Sensitive paths such as ~/.ssh are explicitly denied

    Seatbelt can open or close the network wholesale but cannot filter by
    domain, so a domain allowlist is reported as ignored (the network ends
    up fully open) rather than silently downgraded.
    """

    _ENFORCED_FIELDS = frozenset(
        {"mounts", "deny_paths", "platform_hints"},
    )

    _ENFORCEMENT_HINTS = {
        "network_allow": NETWORK_DOMAIN_HINT,
        "platform_hints": (
            "Only 'seatbelt_extra_rules' is compiled into the Seatbelt "
            "profile; every other key is dropped."
        ),
    }

    def _enforced_fields(self) -> frozenset:
        enforced = set(self._ENFORCED_FIELDS)
        if network_allow_is_absolute(self._config):
            enforced.add("network_allow")
        # Reported per field, not per key, so a dict mixing a supported key
        # with an unknown one is reported wholesale. That errs loud: the
        # message lists every key, which is what makes a typo findable.
        if not set(self._config.platform_hints) <= _SUPPORTED_HINT_KEYS:
            enforced.discard("platform_hints")
        return frozenset(enforced)

    @staticmethod
    def _sanitize_seatbelt_path(path: str) -> str:
        """Sanitize a filesystem path for safe embedding in a Seatbelt profile.

        Prevents Seatbelt rule injection by escaping characters that could
        break out of the S-expression string literal (double-quote,
        backslash, newlines, and parentheses).

        Raises:
            ValueError: if the path contains control characters other than
                common whitespace (tab).
        """
        # Reject newlines — no valid filesystem path contains them and they
        # can break the profile grammar.
        if "\n" in path or "\r" in path:
            raise ValueError(
                "Seatbelt path contains newlines "
                f"(possible injection): {path!r}",
            )
        if any(
            (ord(ch) < 0x20 and ch != "\t") or ord(ch) == 0x7F for ch in path
        ):
            raise ValueError(
                "Seatbelt path contains control characters "
                f"(possible injection): {path!r}",
            )
        # Escape backslash first (order matters), then double-quote.
        path = path.replace("\\", "\\\\")
        path = path.replace('"', '\\"')
        return path

    @staticmethod
    def _normalize_posix_path(path: str) -> str:
        """Normalize a POSIX path and collapse leading double slashes."""
        normalized = posixpath.normpath(path)
        if normalized.startswith("//"):
            normalized = "/" + normalized.lstrip("/")
        return normalized

    @classmethod
    def _anchor_deny_path(
        cls,
        raw_path: str,
        base_dir: str,
        use_posix_fs: bool,
    ) -> str:
        """Expand ``~`` and anchor a relative deny path."""
        pathmod = os.path if use_posix_fs else posixpath
        expanded = os.path.expanduser(raw_path)
        if not use_posix_fs and raw_path.startswith("~"):
            expanded = expanded.replace("\\", "/")
        if pathmod.isabs(expanded):
            return expanded
        if base_dir:
            return pathmod.join(base_dir, expanded)
        if use_posix_fs:
            return os.path.abspath(expanded)
        return pathmod.join(os.getcwd().replace("\\", "/"), expanded)

    @classmethod
    def _walk_symlink_chain(
        cls,
        path: str,
        max_hops: int = _MAX_SYMLINK_HOPS,
    ) -> tuple[list[str], list[str]]:
        """Walk every component and symlink hop of a POSIX path iteratively.

        Returns ``(targets, extra_ancestors)`` where ``targets`` contains
        every intermediate and final target path along the symlink chain, and
        ``extra_ancestors`` records traversed symlinked ancestor directories
        so they can be protected from unlink/rename without blocking normal
        sibling operations inside them.
        """
        targets: list[str] = []
        extra_ancestors: list[str] = []
        current = "/"
        remaining = deque(comp for comp in path.split("/") if comp)
        visited_states: set[tuple[str, tuple[str, ...]]] = set()
        hops = 0
        completed = True

        while remaining:
            comp = remaining.popleft()
            if comp == ".":
                continue
            if comp == "..":
                current = posixpath.dirname(current)
                continue

            candidate = cls._normalize_posix_path(
                posixpath.join(current, comp),
            )
            try:
                is_link = os.path.islink(candidate)
            except OSError:
                is_link = False

            if not is_link:
                current = candidate
                continue

            if not remaining:
                targets.append(candidate)
            else:
                extra_ancestors.append(candidate)
                if ".." not in remaining:
                    targets.append(
                        cls._normalize_posix_path(
                            posixpath.join(candidate, *remaining),
                        ),
                    )

            state = (candidate, tuple(remaining))
            if state in visited_states or hops >= max_hops:
                completed = False
                break
            visited_states.add(state)
            hops += 1

            try:
                link_target = os.readlink(candidate)
            except OSError:
                current = candidate
                continue

            if link_target.startswith("/"):
                current = "/"
            link_parts = [part for part in link_target.split("/") if part]
            remaining.extendleft(reversed(link_parts))

        if completed:
            targets.append(current)
        return targets, extra_ancestors

    @classmethod
    def _collect_deny_ancestors(
        cls,
        target_paths: list[str],
        extra_ancestors: list[str],
        use_posix_fs: bool,
    ) -> list[str]:
        """Collect deduplicated non-root ancestors for ``file-write-unlink``."""
        target_set = set(target_paths)
        ancestors: list[str] = []
        seen: set[str] = set()

        def _add_chain(start: str) -> None:
            cur = cls._normalize_posix_path(start)
            while cur and cur != "/":
                if use_posix_fs and is_volume_root(cur):
                    break
                if cur not in target_set and cur not in seen:
                    seen.add(cur)
                    ancestors.append(cur)
                parent = posixpath.dirname(cur)
                if parent == cur:
                    break
                cur = parent

        for target in target_paths:
            parent = posixpath.dirname(target)
            if parent != target:
                _add_chain(parent)
        for extra in extra_ancestors:
            _add_chain(extra)
        return ancestors

    def _resolve_deny_paths(
        self,
        cwd: Optional[str] = None,
    ) -> tuple[list[str], list[str]]:
        """Resolve configured ``deny_paths`` to targets and protected ancestors.

        Expands ``~``, anchors relative paths against ``workspace_dir`` (or
        the effective execution ``cwd`` / current working directory when
        ``workspace_dir`` is unset), collapses leading double slashes, walks
        every symlink hop iteratively, and returns both full-deny target paths
        and non-root ancestor directories that must block unlink/rename.
        """
        resolved: list[str] = []
        seen: set[str] = set()
        extra_ancestors: list[str] = []
        use_posix_fs = os.name == "posix"

        anchor_dir = self._config.workspace_dir or cwd or ""
        base_dir = ""
        if anchor_dir:
            expanded_base = os.path.expanduser(anchor_dir)
            base_dir = self._normalize_posix_path(
                os.path.abspath(expanded_base)
                if use_posix_fs
                else expanded_base.replace("\\", "/"),
            )

        def _add_target(candidate: str) -> None:
            norm = self._normalize_posix_path(candidate)
            if norm in seen:
                return
            seen.add(norm)
            if norm == "/" or (use_posix_fs and is_volume_root(norm)):
                logger.warning(
                    "MacOSSandbox: skipping volume root %r in deny_paths "
                    "to avoid blocking system paths.",
                    norm,
                )
                return
            resolved.append(norm)

        for raw_path in self._config.deny_paths:
            if not raw_path:
                continue
            # Validate early so control characters / newlines raise a clear
            # ValueError before filesystem calls (e.g. lstat/readlink on NUL).
            self._sanitize_seatbelt_path(raw_path)

            expanded = self._anchor_deny_path(
                raw_path,
                base_dir,
                use_posix_fs,
            )
            normalized = self._normalize_posix_path(expanded)

            if not use_posix_fs:
                _add_target(normalized)
                continue

            if ".." not in expanded.split("/"):
                _add_target(normalized)

            walked_targets, walked_ancestors = self._walk_symlink_chain(
                expanded,
            )
            for target in walked_targets:
                _add_target(target)
            extra_ancestors.extend(walked_ancestors)

        ancestors = self._collect_deny_ancestors(
            resolved,
            extra_ancestors,
            use_posix_fs,
        )
        return resolved, ancestors

    def _compile_seatbelt_profile(  # noqa: E501  pylint: disable=too-many-branches,too-many-statements
        self,
        cwd: Optional[str] = None,
    ) -> str:
        """Build the Seatbelt .sb policy string."""
        config = self._config
        _san = self._sanitize_seatbelt_path  # shorthand
        lines = [
            "(version 1)",
            "",
            "(deny default)",
            "",
            "; Basic system operations",
            "(allow process-exec*)",
            "(allow process-fork)",
            "(allow signal)",
            "(allow sysctl-read)",
            "",
            "; System file access (readonly)",
            "(allow file-read*",
            '  (subpath "/System")',
            '  (subpath "/usr/lib")',
            '  (subpath "/usr/share")',
            '  (subpath "/Library")',
            '  (subpath "/private/var/db/timezone")',
            '  (literal "/dev/null")',
            '  (literal "/dev/zero")',
            '  (literal "/dev/random")',
            '  (literal "/dev/urandom")',
            '  (literal "/dev/tty")',
            '  (literal "/dev/dtracehelper")',
            ")",
            "",
            "; Mach operations",
            "(allow mach-lookup)",
            "(allow ipc-posix-shm)",
            "",
            "; Sysctl operations",
            "(allow sysctl-read",
            '  (sysctl-name-prefix "hw.")',
            '  (sysctl-name-prefix "kern.")',
            '  (sysctl-name-prefix "machdep.cpu.")',
            ")",
        ]

        # Network
        lines.append("")
        lines.append("; Network")
        if config.network_allow and ("*" in config.network_allow):
            lines.append(
                "; WARNING: Domain-level filtering not implemented",
            )
            domains = [d for d in config.network_allow if d != "*"]
            if domains:
                lines.append(
                    "; The following domains are in allowedDomains "
                    "but not enforced:",
                )
                for d in domains:
                    lines.append(f";   - {d}")
            lines.append("; All network access is allowed")
            lines.append("(allow network*)")
        elif config.network_allow:
            lines.append(
                "; Partial network (domain filtering not enforceable)",
            )
            lines.append("(allow network*)")
        else:
            lines.append("(deny network*)")

        # File read paths
        lines.append("")
        lines.append("; File read")
        if config.allow_read_all:
            # deny-list mode: allow reading everything, then deny
            # specific paths
            lines.append("(allow file-read*)")
        else:
            # allow-list mode: only allow reading declared mounts
            for mount in config.mounts:
                lines.append("(allow file-read*")
                lines.append(f'  (subpath "{_san(mount.path)}"))')

        # File write paths (whitelist)
        lines.append("")
        lines.append("; File write")
        # Always allow /dev/null, /dev/zero, /dev/tty, /tmp
        write_always = [
            "/dev/null",
            "/dev/zero",
            "/dev/tty",
            "/tmp",
            "/private/tmp",
        ]
        for p in write_always:
            lines.append("(allow file-write*")
            lines.append(f'  (subpath "{p}"))')

        # Workspace and explicit mounts
        for mount in config.mounts:
            if mount.writable:
                lines.append("(allow file-write*")
                lines.append(f'  (subpath "{_san(mount.path)}"))')

        # Executable control
        non_exec_mounts = [m for m in config.mounts if not m.executable]
        if non_exec_mounts:
            lines.append("")
            lines.append("; Deny execution in specific paths")
            for mount in non_exec_mounts:
                lines.append("(deny process-exec*")
                lines.append(f'  (subpath "{_san(mount.path)}"))')

        # Deny sensitive paths (read + write + exec) and protect their
        # non-root ancestors from rename/unlink bypasses.
        # Seatbelt evaluates rules last-match-wins, so these rules MUST be
        # emitted after all generated file-read*, file-write* (including
        # /tmp, /private/tmp, and writable mounts), and process-exec* allows.
        denied_paths, denied_ancestors = self._resolve_deny_paths(cwd=cwd)
        if denied_paths or denied_ancestors:
            lines.append("")
            lines.append("; Denied sensitive paths")
            for denied_path in denied_paths:
                sanitized = _san(denied_path)
                lines.append("(deny file-read*")
                lines.append(f'  (subpath "{sanitized}"))')
                lines.append("(deny file-write*")
                lines.append(f'  (subpath "{sanitized}"))')
                lines.append("(deny process-exec*")
                lines.append(f'  (subpath "{sanitized}"))')
            for ancestor in denied_ancestors:
                sanitized = _san(ancestor)
                lines.append("(deny file-write-unlink")
                lines.append(f'  (literal "{sanitized}"))')

        # Platform hints: extra seatbelt rules
        # WARNING: seatbelt_extra_rules is an ADMIN-ONLY escape hatch.
        # Content is embedded verbatim — it MUST NOT come from user input
        # or untrusted approval flows.
        extra_rules = config.platform_hints.get("seatbelt_extra_rules")
        if extra_rules:
            if "\n" in str(extra_rules):
                logger.warning(
                    "MacOSSandbox: seatbelt_extra_rules contains newlines; "
                    "verify this is from a trusted admin source.",
                )
            lines.append("")
            lines.append(
                "; Platform hints: extra rules (admin-only, verbatim)",
            )
            lines.append(str(extra_rules))

        return "\n".join(lines)

    async def execute(
        self,
        cmd: str,
        cwd: Optional[str] = None,
    ) -> ExecutionResult:
        """Execute via ``sandbox-exec -p '<profile>' /bin/bash -c '<cmd>'``."""
        effective_cwd = cwd or self._config.workspace_dir or None
        profile = self._compile_seatbelt_profile(cwd=effective_cwd)
        cwd = effective_cwd

        # Find shell
        shell = os.environ.get("SHELL", "/bin/bash")
        if not os.path.exists(shell):
            shell = "/bin/bash"

        # Build subprocess env: inherit + apply env_vars (overrides)
        env = dict(os.environ)
        if self._config.env_vars:
            env.update(self._config.env_vars)

        start = time.monotonic()
        try:
            self._process = await asyncio.create_subprocess_exec(
                "sandbox-exec",
                "-p",
                profile,
                shell,
                "-c",
                cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
                start_new_session=True,
            )
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                communicate_shell_process(self._process),
                timeout=self._config.timeout_seconds,
            )
            duration_ms = int((time.monotonic() - start) * 1000)
            stdout = stdout_bytes.decode("utf-8", errors="replace")
            stderr = stderr_bytes.decode("utf-8", errors="replace")

            # Detect sandbox violation from stderr.
            # Use precise regex against Seatbelt's actual diagnostic
            # shapes so legitimate application output containing
            # tokens like "deny" or "sandbox" is not mis-flagged.
            violation = None
            if (
                self._process.returncode != 0
                and _SEATBELT_VIOLATION_RE.search(stderr)
            ):
                violation = stderr.strip()

            return ExecutionResult(
                exit_code=self._process.returncode or 0,
                stdout=stdout,
                stderr=stderr,
                timed_out=False,
                duration_ms=duration_ms,
                sandbox_violation=violation,
            )
        except asyncio.TimeoutError:
            duration_ms = int((time.monotonic() - start) * 1000)
            await self.stop()
            return ExecutionResult(
                exit_code=-1,
                stdout="",
                stderr="Command timed out",
                timed_out=True,
                duration_ms=duration_ms,
            )
        except asyncio.CancelledError:
            await self.stop()
            raise
        except Exception as e:
            duration_ms = int((time.monotonic() - start) * 1000)
            await self.stop()
            return ExecutionResult(
                exit_code=-1,
                stdout="",
                stderr=str(e),
                duration_ms=duration_ms,
            )
