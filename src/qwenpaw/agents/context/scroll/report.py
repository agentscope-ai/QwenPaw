# -*- coding: utf-8 -*-
"""Bounded, content-free diagnostics for /history compact."""
from typing import Literal
import math

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class CompactCheck(BaseModel):
    """Estimates taken directly from one completed Scroll check."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    before: int = Field(ge=0)
    margin: int = Field(ge=0)
    after: int = Field(ge=0)
    trigger: float = Field(ge=0)
    window: int = Field(gt=0)
    forced: bool
    outcome: Literal[
        "at_or_below_trigger",
        "persist_failed",
        "persist_failed_unfit",
        "decision_compaction_below_trigger",
        "pre_trimmed_below_trigger",
        "unfit",
        "done",
    ]
    decision: Literal["skipped", "unchanged", "applied"]
    folded: int = Field(ge=0)
    evicted: int = Field(ge=0)
    summary: Literal["skipped", "updated", "failed"]
    retries: int = Field(ge=0)

    def render(self) -> str:
        mode = "forced" if self.forced else "automatic"
        op = ">" if self.before > self.trigger else "<="
        # Integer estimates exceed a fractional trigger iff they exceed
        # its floor. Avoid rounding the threshold up on large windows.
        cutoff = math.floor(self.trigger)
        return (
            f"{mode}, window {self.window}\n"
            f"- Input {self.before - self.margin} + margin {self.margin}"
            f" = {self.before} {op} {cutoff} (trigger floor)\n"
            f"- {self.outcome.replace('_', ' ')}, after {self.after}\n"
            f"- Decision preview {self.decision}, folded {self.folded},"
            f" evicted {self.evicted}, summary {self.summary}"
            f" (retries {self.retries})"
        )


class CompactionReport(BaseModel):
    """Quiet checks must not hide the last attempt to relieve pressure."""

    latest: CompactCheck | None = None
    pressure: CompactCheck | None = None

    @classmethod
    def restore(cls, state):
        """Ignore missing or malformed diagnostics in old checkpoints."""
        try:
            return cls.model_validate(state)
        except ValidationError:
            return cls()

    def record(self, check: CompactCheck) -> None:
        self.latest = check
        if check.before > check.trigger:
            self.pressure = check

    def render(self) -> str:
        if not self.latest:
            return "No Scroll compaction check recorded for this session."
        text = (
            "**Scroll input estimates** (last check, not provider usage)\n\n"
            + self.latest.render()
        )
        if self.pressure and self.pressure != self.latest:
            text += (
                "\n\n**Last over-trigger check**\n\n" + self.pressure.render()
            )
        return text
