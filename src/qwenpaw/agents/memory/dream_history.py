# -*- coding: utf-8 -*-
"""Persist Dream successes and the start of the current schedule per workspace."""

from datetime import datetime, timezone
import logging
from pathlib import Path

from filelock import FileLock, Timeout
from pydantic import AwareDatetime, BaseModel

from ...utils.io_utils import write_json_atomic

logger = logging.getLogger(__name__)


class _Schedule(BaseModel):
    cron: str | None = None
    enabled_at: AwareDatetime | None = None
    last_success: AwareDatetime | None = None


class DreamHistory:
    def __init__(self, working_dir: str):
        self.path = Path(working_dir) / ".dream-schedule.json"
        self.last_success = self._read().last_success

    def _read(self) -> _Schedule:
        try:
            return _Schedule.model_validate_json(self.path.read_bytes())
        except FileNotFoundError:
            return _Schedule()
        except (OSError, ValueError):
            logger.warning(
                "Unable to read Dream schedule history",
                exc_info=True,
            )
            return _Schedule()

    def observe(self, cron: str | None) -> datetime | None:
        """Return the earliest instant from which a missed run can be due."""
        try:
            with FileLock(str(self.path) + ".lock", timeout=1):
                state = self._read()
                self.last_success = state.last_success
                if state.cron != cron or (cron and state.enabled_at is None):
                    state.cron = cron
                    state.enabled_at = (
                        datetime.now(timezone.utc) if cron else None
                    )
                    write_json_atomic(self.path, state.model_dump(mode="json"))
                if not cron or state.enabled_at is None:
                    return None
                return max(
                    state.enabled_at,
                    state.last_success or state.enabled_at,
                )
        except (OSError, Timeout):
            logger.warning(
                "Unable to checkpoint Dream schedule",
                exc_info=True,
            )
            return None

    def record_success(self) -> None:
        try:
            with FileLock(str(self.path) + ".lock", timeout=1):
                state = self._read()
                state.last_success = datetime.now(timezone.utc)
                self.last_success = state.last_success
                write_json_atomic(self.path, state.model_dump(mode="json"))
        except (OSError, Timeout):
            logger.warning("Unable to record Dream success", exc_info=True)
