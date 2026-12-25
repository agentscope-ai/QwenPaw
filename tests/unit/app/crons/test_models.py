# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest
from pydantic import ValidationError

from qwenpaw.app.crons.models import (
    CronJobSpec,
    DispatchSpec,
    DispatchTarget,
    JobRuntimeSpec,
    ScheduleSpec,
    _crontab_dow_to_name,
)
from tests.unit.app.conftest import make_cron_job_spec


# ---------------------------------------------------------------------------
# _crontab_dow_to_name — crontab numeric DOW → abbreviation
# ---------------------------------------------------------------------------


def test_dow_wildcard_passthrough():
    assert _crontab_dow_to_name("*") == "*"


def test_dow_single_numeric_to_name():
    assert _crontab_dow_to_name("0") == "sun"
    assert _crontab_dow_to_name("1") == "mon"
    assert _crontab_dow_to_name("7") == "sun"  # crontab 7 = Sunday


def test_dow_named_passthrough():
    # Already-named values must not be mutated.
    assert _crontab_dow_to_name("mon") == "mon"
    assert _crontab_dow_to_name("fri") == "fri"


def test_dow_comma_list():
    assert _crontab_dow_to_name("1,3,5") == "mon,wed,fri"


def test_dow_range():
    assert _crontab_dow_to_name("1-5") == "mon-fri"


def test_dow_step():
    # */2 on DOW field: wildcard base with step
    assert _crontab_dow_to_name("*/2") == "*/2"


# ---------------------------------------------------------------------------
# ScheduleSpec — cron type
# ---------------------------------------------------------------------------


def test_schedule_cron_normalizes_5_fields():
    spec = ScheduleSpec(type="cron", cron="0 9 * * 1")
    assert spec.cron == "0 9 * * mon"


def test_schedule_cron_normalizes_4_fields():
    spec = ScheduleSpec(type="cron", cron="9 * * 1")
    assert spec.cron == "0 9 * * mon"


def test_schedule_cron_named_dow_unchanged():
    spec = ScheduleSpec(type="cron", cron="0 9 * * mon")
    assert spec.cron == "0 9 * * mon"


def test_schedule_cron_rejects_empty():
    with pytest.raises(ValidationError, match="cron is empty"):
        ScheduleSpec(type="cron", cron="")


def test_schedule_cron_rejects_6_fields():
    with pytest.raises(ValidationError):
        ScheduleSpec(type="cron", cron="0 0 9 * * mon")


def test_schedule_once_requires_run_at():
    with pytest.raises(ValidationError, match="run_at is missing"):
        ScheduleSpec(type="once")


def test_schedule_once_repeat_until_compares_mixed_timezones():
    spec = ScheduleSpec.model_validate(
        {
            "type": "once",
            "timezone": "America/New_York",
            "run_at": "2026-01-10T09:00:00",
            "repeat_every_days": 1,
            "repeat_end_type": "until",
            "repeat_until": "2026-01-10T14:01:00Z",
        },
    )

    assert spec.run_at is not None
    assert spec.run_at.tzinfo is None
    assert spec.repeat_until is not None
    assert spec.repeat_until.utcoffset().total_seconds() == 0
    assert spec.model_dump(mode="json")["run_at"] == "2026-01-10T09:00:00"
    assert spec.model_dump(mode="json")["repeat_until"] == (
        "2026-01-10T14:01:00Z"
    )


def test_schedule_once_repeat_until_compares_reverse_mixed_timezones():
    spec = ScheduleSpec.model_validate(
        {
            "type": "once",
            "timezone": "America/New_York",
            "run_at": "2026-01-10T14:00:00Z",
            "repeat_every_days": 1,
            "repeat_end_type": "until",
            "repeat_until": "2026-01-10T09:01:00",
        },
    )

    assert spec.run_at is not None
    assert spec.run_at.utcoffset().total_seconds() == 0
    assert spec.repeat_until is not None
    assert spec.repeat_until.tzinfo is None


@pytest.mark.parametrize(
    "repeat_until",
    ["2026-01-10T14:00:00Z", "2026-01-10T13:59:00Z"],
)
def test_schedule_once_repeat_until_rejects_non_later_mixed_deadline(
    repeat_until,
):
    with pytest.raises(
        ValidationError,
        match="repeat_until must be later than run_at",
    ):
        ScheduleSpec.model_validate(
            {
                "type": "once",
                "timezone": "America/New_York",
                "run_at": "2026-01-10T09:00:00",
                "repeat_every_days": 1,
                "repeat_end_type": "until",
                "repeat_until": repeat_until,
            },
        )


# ---------------------------------------------------------------------------
# CronJobSpec validation
# ---------------------------------------------------------------------------


def test_cron_job_spec_agent_syncs_request_with_target():
    spec = make_cron_job_spec(user_id="alice", session_id="console:alice")
    assert spec.request is not None
    assert spec.request.user_id == "alice"
    assert spec.request.session_id == "console:alice"


def test_cron_job_spec_text_rejects_empty_text():
    with pytest.raises(ValidationError, match="text is empty"):
        CronJobSpec(
            name="Bad",
            schedule=ScheduleSpec(type="cron", cron="0 9 * * mon"),
            task_type="text",
            text="",
            dispatch=DispatchSpec(
                target=DispatchTarget(user_id="u1", session_id="console:u1"),
            ),
        )


def test_dispatch_silent_defaults_to_false():
    dispatch = DispatchSpec(
        target=DispatchTarget(user_id="u1", session_id="console:u1"),
    )

    assert dispatch.silent is False


def test_cron_job_spec_agent_accepts_silent_delivery():
    payload = make_cron_job_spec().model_dump(mode="json")
    payload["dispatch"]["silent"] = True

    spec = CronJobSpec.model_validate(payload)

    assert spec.dispatch.silent is True


def test_cron_job_spec_text_rejects_silent_delivery():
    with pytest.raises(
        ValidationError,
        match="silent delivery is only supported for agent tasks",
    ):
        CronJobSpec(
            name="Silent text",
            schedule=ScheduleSpec(type="cron", cron="0 9 * * mon"),
            task_type="text",
            text="Hello",
            dispatch=DispatchSpec(
                target=DispatchTarget(
                    user_id="u1",
                    session_id="console:u1",
                ),
                silent=True,
            ),
        )


# ---------------------------------------------------------------------------
# JobRuntimeSpec — per-job thinking
# ---------------------------------------------------------------------------


def test_job_runtime_thinking_defaults_are_backward_compatible():
    runtime = JobRuntimeSpec()

    assert runtime.thinking_level == "inherit"
    assert runtime.thinking_budget is None

    payload = make_cron_job_spec().model_dump(mode="json")
    payload["runtime"].pop("thinking_level")
    payload["runtime"].pop("thinking_budget")

    spec = CronJobSpec.model_validate(payload)

    assert spec.runtime.thinking_level == "inherit"
    assert spec.runtime.thinking_budget is None


@pytest.mark.parametrize(
    "level",
    [
        "inherit",
        "off",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ],
)
def test_job_runtime_accepts_effort_thinking_levels(level):
    assert JobRuntimeSpec(thinking_level=level).thinking_level == level


def test_job_runtime_accepts_budget_thinking_level():
    runtime = JobRuntimeSpec(
        thinking_level="budget",
        thinking_budget=2048,
    )

    assert runtime.thinking_level == "budget"
    assert runtime.thinking_budget == 2048


@pytest.mark.parametrize(
    "payload",
    [
        {"thinking_level": "budget"},
        {"thinking_budget": 2048},
        {"thinking_level": "off", "thinking_budget": 2048},
        {"thinking_level": "enabled"},
        {"thinking_level": "high", "thinking_budget": 0},
    ],
)
def test_job_runtime_rejects_invalid_thinking_settings(payload):
    with pytest.raises(ValidationError):
        JobRuntimeSpec.model_validate(payload)


def test_cron_job_spec_roundtrip_preserves_thinking_settings():
    payload = make_cron_job_spec().model_dump(mode="json")
    payload["runtime"]["thinking_level"] = "off"

    spec = CronJobSpec.model_validate(payload)
    reloaded = CronJobSpec.model_validate(spec.model_dump(mode="json"))

    assert reloaded.runtime.thinking_level == "off"
    assert reloaded.runtime.thinking_budget is None
