# -*- coding: utf-8 -*-
"""Logging setup for application logging and optional file output."""

import logging
import logging.handlers
import json
import os
import platform
import re
import sys
from pathlib import Path

from ..constant import PROJECT_NAME, WORKING_DIR

# Rotating file handler limits (idempotent add avoids duplicate handlers)
_LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MiB
_LOG_BACKUP_COUNT = 3
_LOG_MAX_SIZE_ENV = "QWENPAW_LOG_MAX_SIZE"
_LOG_BACKUP_COUNT_ENV = "QWENPAW_LOG_MAX_BACKUPS"


_LEVEL_MAP = {
    "critical": logging.CRITICAL,
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "info": logging.INFO,
    "debug": logging.DEBUG,
}

# Top-level name for this package; only loggers under this name are shown.
LOG_NAMESPACE = PROJECT_NAME.lower()

# Canonical log file name and path — import these instead of reconstructing.
LOG_FILE_BASENAME = f"{LOG_NAMESPACE}.log"
LOG_FILE_PATH = WORKING_DIR / LOG_FILE_BASENAME

_LOG_SIZE_PATTERN = re.compile(r"^\s*(\d+)\s*([kmgt]?i?b?)?\s*$", re.I)
_LOG_SIZE_FACTORS = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1024**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1024**3,
    "gib": 1024**3,
    "t": 1024**4,
    "tb": 1024**4,
    "tib": 1024**4,
}


def _parse_log_size(value: str) -> int:
    """Parse a positive byte count with an optional binary size suffix."""
    match = _LOG_SIZE_PATTERN.fullmatch(value)
    if match is None:
        raise ValueError("expected bytes or a K/KB/KiB-style size")
    amount = int(match.group(1))
    if amount <= 0:
        raise ValueError("size must be greater than zero")
    suffix = (match.group(2) or "").lower()
    factor = _LOG_SIZE_FACTORS.get(suffix)
    if factor is None:
        raise ValueError(f"unsupported size suffix: {suffix}")
    return amount * factor


def _resolve_log_rotation_settings() -> tuple[int, int]:
    """Resolve rotation settings from the environment with safe defaults."""
    logger = logging.getLogger(LOG_NAMESPACE)
    max_bytes = _LOG_MAX_BYTES
    backup_count = _LOG_BACKUP_COUNT

    raw_size = os.getenv(_LOG_MAX_SIZE_ENV)
    if raw_size is not None:
        try:
            max_bytes = _parse_log_size(raw_size)
        except ValueError as exc:
            logger.warning(
                "Ignoring invalid %s=%r (%s); using %s bytes",
                _LOG_MAX_SIZE_ENV,
                raw_size,
                exc,
                _LOG_MAX_BYTES,
            )

    raw_backups = os.getenv(_LOG_BACKUP_COUNT_ENV)
    if raw_backups is not None:
        try:
            backup_count = int(raw_backups.strip())
            if backup_count < 0:
                raise ValueError("backup count must be non-negative")
        except ValueError as exc:
            backup_count = _LOG_BACKUP_COUNT
            logger.warning(
                "Ignoring invalid %s=%r (%s); using %s",
                _LOG_BACKUP_COUNT_ENV,
                raw_backups,
                exc,
                _LOG_BACKUP_COUNT,
            )

    return max_bytes, backup_count


def sanitize_log_value(value: object) -> str:
    """Escape line breaks in untrusted values before structured logging."""
    return str(value).replace("\r", "\\r").replace("\n", "\\n")


def _enable_windows_ansi() -> None:
    """Enable ANSI escape code support on Windows 10+."""
    if platform.system() != "Windows":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        # STD_OUTPUT_HANDLE = -11, ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_ulong()  # pylint: disable=no-value-for-parameter
        kernel32.GetConsoleMode(handle, ctypes.byref(mode))
        kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


# Call once at import time
_enable_windows_ansi()


def _sdk_log_suffix(record: logging.LogRecord) -> str:
    identity = getattr(record, "sdk_context", None)
    if not isinstance(identity, dict):
        return ""
    return " | " + json.dumps(
        {
            "sdk_context": identity,
            "sdk_fields": getattr(record, "sdk_fields", {}),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


class ColorFormatter(logging.Formatter):
    COLORS = {
        logging.DEBUG: "\033[34m",
        logging.INFO: "\033[32m",
        logging.WARNING: "\033[33m",
        logging.ERROR: "\033[31m",
        logging.CRITICAL: "\033[41m\033[97m",
    }
    RESET = "\033[0m"

    def format(self, record):
        # Disable colors if output is not a terminal (e.g. piped/redirected)
        use_color = hasattr(sys.stderr, "isatty") and sys.stderr.isatty()
        color = self.COLORS.get(record.levelno, "") if use_color else ""
        reset = self.RESET if use_color else ""
        level = f"{color}{record.levelname}{reset}"

        full_path = record.pathname
        cwd = os.getcwd()
        # Use os.path for cross-platform path prefix stripping
        try:
            if os.path.commonpath([full_path, cwd]) == cwd:
                full_path = os.path.relpath(full_path, cwd)
        except ValueError:
            # Different drives on Windows (e.g., C: vs D:) are not comparable.
            pass

        prefix = f"{level} {full_path}:{record.lineno}" + _sdk_log_suffix(
            record,
        )
        original_msg = super().format(record)

        return f"{prefix} | {original_msg}"


class _SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler that tolerates Windows file-locking errors.

    On Windows, ``os.rename()`` inside ``doRollover()`` raises
    ``PermissionError`` when the log file is held open by another
    process (e.g. a log viewer or the debug-log console reader).
    This subclass catches the error, reopens the stream so logging
    continues without data loss, and defers rotation to the next
    size-exceeding emit.
    """

    def doRollover(self):
        try:
            super().doRollover()
        except PermissionError:
            if self.stream:
                self.stream.close()
            self.stream = self._open()


class PlainFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        full_path = record.pathname
        cwd = os.getcwd()
        try:
            if os.path.commonpath([full_path, cwd]) == cwd:
                full_path = os.path.relpath(full_path, cwd)
        except ValueError:
            pass

        prefix = (
            f"{record.levelname} | {full_path}:{record.lineno}"
            + _sdk_log_suffix(
                record,
            )
        )
        formatted_time = self.formatTime(record, self.datefmt)
        msg = f"{formatted_time} | {prefix} | {record.getMessage()}"

        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            msg = msg + "\n" + record.exc_text
        if record.stack_info:
            msg = msg + "\n" + self.formatStack(record.stack_info)

        return msg


class SuppressPathAccessLogFilter(logging.Filter):
    """
    Filter out uvicorn access log lines whose message contains any of the
    given path substrings. path_substrings: list of substrings; if any
    appears in the log message, the record is suppressed.
    Empty list = allow all.
    """

    def __init__(self, path_substrings: list[str]) -> None:
        super().__init__()
        self.path_substrings = path_substrings

    def filter(self, record: logging.LogRecord) -> bool:
        if not self.path_substrings:
            return True
        try:
            msg = record.getMessage()
            return not any(s in msg for s in self.path_substrings)
        except Exception:
            return True


def setup_logger(level: int | str = logging.INFO):
    """Configure logging to only output from this package, not deps."""
    log_format = "%(asctime)s | %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"

    if isinstance(level, str):
        level = _LEVEL_MAP.get(level.lower(), logging.INFO)

    formatter = ColorFormatter(log_format, datefmt)

    # Suppress third-party: set root logger level and configure handlers.
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(
            handler,
            (logging.FileHandler, logging.handlers.RotatingFileHandler),
        ):
            handler.setLevel(logging.INFO)
        else:
            handler.setLevel(logging.WARNING)

    # Only attach handler to the project namespace
    # so only app logs are printed.
    logger = logging.getLogger(LOG_NAMESPACE)
    logger.setLevel(level)
    logger.propagate = False
    if not logger.handlers:
        # Use sys.stderr directly. Wrapping sys.stderr.buffer in a
        # TextIOWrapper takes ownership of the buffer and closes it on GC,
        # which corrupts sys.stderr for subsequent tests/code.
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    return logger


class _FrameworkWarningFilter(logging.Filter):
    """Keep framework INFO out of the shared project log file.

    The file handler is also attached to the qwenpaw logger, so its level
    stays at INFO. AgentScope writes to the ``as`` logger and disables
    propagation; WARNING+ must still reach qwenpaw.log without raising
    that logger's level (its own stderr handler stays at INFO).
    """

    _prefixes = ("as", "agentscope", "apscheduler")

    def filter(self, record: logging.LogRecord) -> bool:
        name = record.name
        for prefix in self._prefixes:
            if name == prefix or name.startswith(prefix + "."):
                return record.levelno >= logging.WARNING
        return True


def _ensure_framework_warning_filter(handler: logging.Handler) -> None:
    if any(
        isinstance(item, _FrameworkWarningFilter) for item in handler.filters
    ):
        return
    handler.addFilter(_FrameworkWarningFilter())


def _attach_logger_file_handler(
    logger_name: str,
    file_handler: logging.Handler,
    *,
    level: int,
    adjust_level: bool = True,
) -> None:
    """Attach a shared file handler to another logger namespace.

    Keeps ``propagate`` as the target logger left it so records still reach
    that logger's own handlers. ``adjust_level`` is for loggers that should
    move to ``level`` (apscheduler). AgentScope's ``as`` logger must keep
    the level it configured for its stderr handler.
    """
    target = logging.getLogger(logger_name)
    if adjust_level:
        target.setLevel(level)
    base = getattr(file_handler, "baseFilename", None)
    for handler in target.handlers:
        handler_base = getattr(handler, "baseFilename", None)
        if (
            base is not None
            and handler_base is not None
            and Path(handler_base).resolve() == Path(base).resolve()
        ):
            return
    target.addHandler(file_handler)


def _attach_framework_file_handlers(file_handler: logging.Handler) -> None:
    """Copy WARNING+ from framework loggers into the project log file."""
    _ensure_framework_warning_filter(file_handler)
    _attach_logger_file_handler(
        "apscheduler",
        file_handler,
        level=logging.WARNING,
    )
    for logger_name in ("agentscope", "as"):
        _attach_logger_file_handler(
            logger_name,
            file_handler,
            level=logging.WARNING,
            adjust_level=False,
        )


def create_rotating_file_handler(
    log_path: Path,
) -> logging.handlers.RotatingFileHandler:
    """Create a rotating file handler with the configured rotation limits."""
    max_bytes, backup_count = _resolve_log_rotation_settings()
    return _SafeRotatingFileHandler(
        log_path,
        encoding="utf-8",
        maxBytes=max_bytes,
        backupCount=backup_count,
    )


def add_project_file_handler(log_path: Path) -> logging.FileHandler:
    """Add a rotating file handler to the project logger for daemon logs.

    Uses _SafeRotatingFileHandler on all platforms with automatic log
    rotation. Defaults to 5 MiB per file and 3 backups; deployments can
    override these with QWENPAW_LOG_MAX_SIZE and QWENPAW_LOG_MAX_BACKUPS.
    On Windows, rotation errors caused by file locking are tolerated.

    Idempotent: if the logger already has a file handler for the same path,
    no new handler is added (avoids duplicate lines and leaked descriptors
    when lifespan runs multiple times in the same process).

    Args:
        log_path: Path to the log file.

    Returns:
        The file handler that owns ``log_path``.
    """
    log_path = Path(log_path).resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOG_NAMESPACE)
    for handler in logger.handlers:
        if (
            isinstance(handler, logging.FileHandler)
            and Path(handler.baseFilename).resolve() == log_path
        ):
            _attach_framework_file_handlers(handler)
            return handler

    file_handler = create_rotating_file_handler(log_path)

    file_handler.setLevel(logger.level or logging.INFO)

    file_handler.setFormatter(
        PlainFormatter("%(asctime)s | %(message)s", "%Y-%m-%d %H:%M:%S"),
    )
    logger.addHandler(file_handler)
    _attach_framework_file_handlers(file_handler)
    return file_handler
