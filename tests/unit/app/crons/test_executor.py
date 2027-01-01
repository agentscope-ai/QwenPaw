# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest

from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.crons.executor import CronExecutor
from qwenpaw.app.crons.models import (
    CronJobRequest,
    DispatchSpec,
    DispatchTarget,
)
from qwenpaw.app.task_tracker import TaskTracker
from qwenpaw.schemas import Event, RunStatus
from qwenpaw.app.crons.models import DispatchSpec, DispatchTarget
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.runtime.session_input import SessionInput
from qwenpaw.schemas import AgentRequest, Event, Message, RunStatus
from tests.unit.app.conftest import make_cron_job_spec


class _Workspace:
    chat_manager = None
    transcript_store = None
    session = None
    config = SimpleNamespace(backend="qwenpaw")
    chat_harness = Workspace.chat_harness

    def __init__(self, events=None) -> None:
        self.sessions = SessionRegistry()
        self.events_consumed = 0
        self.events = (
            events
            if events is not None
            else (
                Event(object="message", status=RunStatus.InProgress),
                Event(object="response", status=RunStatus.Completed),
            )
        )
        self.requests = []

    async def stream_query(self, request):
        self.requests.append(request.model_dump(exclude_unset=True))
        self.host_approval = getattr(request, "_host_approval", False)
        for event in self.events:
            self.events_consumed += 1
            yield event


def _patch_trace_storage(monkeypatch):
    monkeypatch.setattr(
        "qwenpaw.app.crons.executor.create_trace",
        AsyncMock(),
    )
    finalize_trace = AsyncMock()
    monkeypatch.setattr(
        "qwenpaw.app.crons.executor.finalize_trace",
        finalize_trace,
    )
    return finalize_trace


@pytest.mark.asyncio
async def test_silent_agent_job_runs_without_channel_delivery(monkeypatch):
    workspace = _Workspace()
    channel_manager = AsyncMock()
    job = make_cron_job_spec(job_id="silent-job")
    job.dispatch = DispatchSpec(
        target=DispatchTarget(user_id="u1", session_id="console:u1"),
        silent=True,
    )

    finalize_trace = _patch_trace_storage(monkeypatch)

    result = await CronExecutor(
        workspace=workspace,
        channel_manager=channel_manager,
    ).execute(job)

    assert workspace.events_consumed == 2
    channel_manager.send_event.assert_not_awaited()
    assert result["delivery_status"] == "suppressed"
    finalize_trace.assert_awaited_once_with(
        result["run_id"],
        status="success",
        trace=ANY,
    )


@pytest.mark.asyncio
async def test_agent_job_still_delivers_by_default(monkeypatch):
    workspace = _Workspace()
    channel_manager = AsyncMock()
    job = make_cron_job_spec(job_id="normal-job")

    _patch_trace_storage(monkeypatch)

    result = await CronExecutor(
        workspace=workspace,
        channel_manager=channel_manager,
    ).execute(job)

    assert workspace.events_consumed == 2
    assert channel_manager.send_event.await_count == 2
    assert result["delivery_status"] == "success"


@pytest.mark.asyncio
async def test_job_thinking_override_is_request_scoped(monkeypatch):
    workspace = _Workspace()
    channel_manager = AsyncMock()
    job = make_cron_job_spec(job_id="thinking-job")
    job.runtime.thinking_level = "off"
    job.request = CronJobRequest(
        input="ping",
        request_context={"cron_thinking_budget": 4096},
    )

    _patch_trace_storage(monkeypatch)

    await CronExecutor(
        workspace=workspace,
        channel_manager=channel_manager,
    ).execute(job)

    request_context = workspace.requests[0]["request_context"]
    assert request_context["source"] == "cron"
    assert request_context["cron_thinking_level"] == "off"
    assert "cron_thinking_budget" not in request_context


@pytest.mark.asyncio
async def test_job_thinking_budget_is_forwarded(monkeypatch):
    workspace = _Workspace()
    channel_manager = AsyncMock()
    job = make_cron_job_spec(job_id="budget-thinking-job")
    job.runtime.thinking_level = "budget"
    job.runtime.thinking_budget = 4096

    _patch_trace_storage(monkeypatch)

    await CronExecutor(
        workspace=workspace,
        channel_manager=channel_manager,
    ).execute(job)

    request_context = workspace.requests[0]["request_context"]
    assert request_context["cron_thinking_level"] == "budget"
    assert request_context["cron_thinking_budget"] == 4096


@pytest.mark.asyncio
async def test_inherit_thinking_adds_no_request_override(monkeypatch):
    workspace = _Workspace()
    channel_manager = AsyncMock()
    job = make_cron_job_spec(job_id="inherit-thinking-job")
    job.request = CronJobRequest(
        input="ping",
        request_context={
            "cron_thinking_level": "high",
            "cron_thinking_budget": 4096,
        },
    )

    _patch_trace_storage(monkeypatch)

    await CronExecutor(
        workspace=workspace,
        channel_manager=channel_manager,
    ).execute(job)

    request_context = workspace.requests[0]["request_context"]
    assert "cron_thinking_level" not in request_context
    assert "cron_thinking_budget" not in request_context
@pytest.mark.parametrize(
    "status",
    [None, RunStatus.InProgress, RunStatus.Completed],
)
async def test_missing_response_cannot_finish_agent_job(monkeypatch, status):
    events = [] if status is None else [Event(object="message", status=status)]
    workspace = _Workspace(events)
    finalize = _patch_trace_storage(monkeypatch)
    executor = CronExecutor(workspace=workspace, channel_manager=AsyncMock())
    with pytest.raises(RuntimeError, match="without a response terminal"):
        await executor.execute(make_cron_job_spec(job_id="incomplete"))
    assert finalize.await_args.kwargs["status"] == "error"
    assert not await workspace.sessions.has_active_tasks()


@pytest.mark.asyncio
async def test_final_mode_delivers_only_last_completed_message(monkeypatch):
    first = Event(
        object="message",
        status=RunStatus.Completed,
        data={"text": "first"},
    )
    progress = Event(object="message", status=RunStatus.InProgress)
    final = Event(
        object="message",
        status=RunStatus.Completed,
        data={"text": "final"},
    )
    workspace = _Workspace(
        [
            first,
            progress,
            final,
            Event(object="response", status=RunStatus.Completed),
        ],
    )
    channel_manager = AsyncMock()
    job = make_cron_job_spec(job_id="final-job")
    job.dispatch = DispatchSpec(
        target=DispatchTarget(user_id="u1", session_id="console:u1"),
        mode="final",
    )

    _patch_trace_storage(monkeypatch)

    result = await CronExecutor(
        workspace=workspace,
        channel_manager=channel_manager,
    ).execute(job)

    assert workspace.events_consumed == 4
    channel_manager.send_event.assert_awaited_once()
    assert channel_manager.send_event.await_args.kwargs["event"] is final
    assert result["delivery_status"] == "success"


@pytest.mark.asyncio
async def test_final_mode_reports_delivery_failure(monkeypatch):
    final = Event(object="message", status=RunStatus.Completed)
    workspace = _Workspace(
        [final, Event(object="response", status=RunStatus.Completed)],
    )
    channel_manager = AsyncMock()
    channel_manager.send_event.side_effect = RuntimeError("channel down")
    job = make_cron_job_spec(job_id="final-failure-job")
    job.dispatch = DispatchSpec(
        target=DispatchTarget(user_id="u1", session_id="console:u1"),
        mode="final",
    )

    _patch_trace_storage(monkeypatch)

    result = await CronExecutor(
        workspace=workspace,
        channel_manager=channel_manager,
    ).execute(job)

    channel_manager.send_event.assert_awaited_once()
    assert result["delivery_status"] == "failed"
    assert "channel down" in result["delivery_error"]


@pytest.mark.asyncio
async def test_final_mode_no_completed_message_returns_no_content(monkeypatch):
    progress = Event(object="message", status=RunStatus.InProgress)
    workspace = _Workspace(
        [progress, Event(object="response", status=RunStatus.Completed)],
    )
    channel_manager = AsyncMock()
    job = make_cron_job_spec(job_id="final-empty-job")
    job.dispatch = DispatchSpec(
        target=DispatchTarget(user_id="u1", session_id="console:u1"),
        mode="final",
    )

    _patch_trace_storage(monkeypatch)

    result = await CronExecutor(
        workspace=workspace,
        channel_manager=channel_manager,
    ).execute(job)

    assert workspace.events_consumed == 2
    channel_manager.send_event.assert_not_awaited()
    assert result["delivery_status"] == "no_content"


@pytest.mark.asyncio
async def test_non_shared_job_reuses_its_dedicated_session(
    monkeypatch,
):
    workspace = _Workspace()
    workspace.chat_manager = AsyncMock()
    workspace.chat_manager.get_or_create_chat.side_effect = [
        SimpleNamespace(id="chat-1"),
        SimpleNamespace(id="chat-2"),
    ]
    channel_manager = AsyncMock()
    job = make_cron_job_spec(
        job_id="imported/job id",
        session_id="../unsafe/" + ("x" * 200),
    )
    job.runtime.share_session = False

    _patch_trace_storage(monkeypatch)

    executor = CronExecutor(
        workspace=workspace,
        channel_manager=channel_manager,
    )
    first = await executor.execute(job)
    second = await executor.execute(job)

    first_session = workspace.requests[0]["session_id"]
    second_session = workspace.requests[1]["session_id"]
    assert first["run_id"] != second["run_id"]
    assert first_session == second_session
    assert first_session == first["session_id"]
    assert second_session == second["session_id"]
    assert first_session.startswith("cron:")
    assert ":job:" in first_session
    assert ":run:" not in first_session
    assert len(first_session) <= 115
    assert re.fullmatch(r"[A-Za-z0-9:._-]+", first_session)
    assert workspace.requests[0]["session_source"] == "cron"
    # The job chose the approval level, whatever chat it runs in.
    assert workspace.host_approval

    chat_calls = workspace.chat_manager.get_or_create_chat.await_args_list
    assert [call.kwargs["session_id"] for call in chat_calls] == [
        first_session,
        second_session,
    ]
    assert all(call.kwargs["source"] == "cron" for call in chat_calls)


@pytest.mark.asyncio
async def test_timeout_preserves_run_reference(monkeypatch):
    from qwenpaw.app.crons.executor import CronExecutionTimeout

    class SlowWorkspace(_Workspace):
        async def stream_query(self, request):
            await asyncio.Event().wait()
            yield

    job = make_cron_job_spec(job_id="timeout-job")
    job.runtime.timeout_seconds = 0.01
    finalize = _patch_trace_storage(monkeypatch)
    executor = CronExecutor(
        workspace=SlowWorkspace(),
        channel_manager=AsyncMock(),
    )
    with pytest.raises(CronExecutionTimeout) as error:
        await executor.execute(job)
    assert error.value.run_id
    finalize.assert_awaited_once_with(
        error.value.run_id,
        status="timeout",
        trace=ANY,
        error="timed out after 0.01s",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop_via",
    ["console", "native_shared", "native_dedicated", "native_display"],
)
async def test_agent_run_is_tracked_by_chat_id_and_can_stop(
    monkeypatch,
    stop_via,
):
    started = asyncio.Event()
    event = Event(object="message", status=RunStatus.InProgress)

    class SlowWorkspace(_Workspace):
        async def stream_query(self, request):
            yield event
            started.set()
            await asyncio.Event().wait()

    workspace = SlowWorkspace()
    workspace.chat_manager = AsyncMock()
    workspace.chat_manager.get_or_create_chat.return_value = SimpleNamespace(
        id="cron-chat",
    )
    job = make_cron_job_spec(
        job_id="tracked-job",
        user_id="alice",
        session_id="conversation",
    )
    if stop_via != "console":
        job.dispatch.channel = "telegram"
        job.runtime.share_session = stop_via != "native_dedicated"
    finalize = _patch_trace_storage(monkeypatch)
    execution = asyncio.create_task(
        CronExecutor(
            workspace=workspace,
            channel_manager=AsyncMock(),
        ).execute(job),
    )

    await asyncio.wait_for(started.wait(), timeout=1)
    assert await workspace.sessions.get_status("cron-chat") == "running"
    prefix, queue = await workspace.sessions.attach_materialized("cron-chat")
    reader = queue.events(prefix)
    sse = await asyncio.wait_for(anext(reader), timeout=1)
    assert sse.startswith("data: ")
    assert '"object":"message"' in sse
    await reader.aclose()
    if stop_via != "console":
        run = workspace.sessions.active_run("cron-chat")
        for sender in ("bob", "alice"):
            # Native channels can address a session by account or sender ID.
            actor, display = sender, f"Display name of {sender}"
            if stop_via == "native_display":
                actor, display = f"account-{sender}", sender
            request = AgentRequest(
                session_id="conversation",
                user_id="alice",
                channel="telegram",
                acl_sender_id=actor,
                channel_meta={"_sdk_sender_id": display},
            )
            envelope = SessionInput.from_request("cron-chat", request)
            envelope.intent = "stop"
            envelope.expected_run_id = run.run_id
            receipt, _ = await workspace.sessions.admit(
                RunRequest(
                    request,
                    None,
                    workspace,
                    "telegram",
                    envelope=envelope,
                ),
            )
            if sender == "bob":
                assert receipt.reason == "run_control_denied"
                assert not run.stopping
            else:
                assert receipt.disposition == "stopped"
    else:
        assert await workspace.sessions.request_stop("cron-chat") is True

    with pytest.raises(asyncio.CancelledError):
        await execution
    assert await workspace.sessions.get_status("cron-chat") == "idle"
    workspace.chat_manager.mark_chat_finished.assert_not_awaited()
    finalize.assert_awaited_once()
    assert finalize.await_args.kwargs["status"] == "cancelled"


@pytest.mark.asyncio
async def test_tracked_agent_run_preserves_execution_error(monkeypatch):
    class FailingWorkspace(_Workspace):
        async def stream_query(self, request):
            raise RuntimeError("agent failed")
            yield

    workspace = FailingWorkspace()
    workspace.chat_manager = AsyncMock()
    workspace.chat_manager.get_or_create_chat.return_value = SimpleNamespace(
        id="cron-chat",
    )
    _patch_trace_storage(monkeypatch)

    with pytest.raises(RuntimeError, match="agent failed"):
        await CronExecutor(
            workspace=workspace,
            channel_manager=AsyncMock(),
        ).execute(make_cron_job_spec(job_id="failing-job"))


@pytest.mark.asyncio
async def test_shared_cron_keeps_user_run_and_reports_terminal_failure(
    monkeypatch,
):
    workspace = _Workspace(
        [
            Message(
                role="assistant",
                status=RunStatus.Completed,
                content=[{"type": "text", "text": "scheduled report"}],
            ),
            Event(
                object="response",
                status=RunStatus.Failed,
                error={"message": "model rejected the report"},
            ),
        ],
    )
    workspace.agent_id = "agent"
    workspace.chat_manager = AsyncMock()
    workspace.chat_manager.get_or_create_chat.return_value = SimpleNamespace(
        id="same-chat",
    )
    finalize = _patch_trace_storage(monkeypatch)
    release = asyncio.Event()

    async def user_reply(_):
        await release.wait()
        yield Event(object="response", status=RunStatus.Completed)

    user_run = workspace.sessions.start_if_idle(
        "same-chat",
        RunRequest(None, user_reply, workspace),
    )
    assert user_run is not None
    job = make_cron_job_spec(job_id="shared")
    job.runtime.share_session = True
    executor = CronExecutor(workspace=workspace, channel_manager=AsyncMock())
    try:
        with pytest.raises(RuntimeError, match="already running"):
            await executor.execute(job)
        assert workspace.sessions.active_run("same-chat") is user_run
        assert not user_run.stopping
        assert not workspace.requests
        assert finalize.await_args.kwargs["trace"].messages == []
    finally:
        release.set()
        await user_run.wait()

    with pytest.raises(RuntimeError, match="model rejected the report"):
        await executor.execute(job)
    assert finalize.await_args.kwargs["status"] == "error"
    assert workspace.sessions.active_run("same-chat") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selection",
    [None, {"provider_id": "p", "model": "chosen:v1"}],
)
async def test_execution_model_override_is_per_request(monkeypatch, selection):
    from unittest.mock import MagicMock
    from qwenpaw.providers import ProviderManager

    workspace = _Workspace()
    job = make_cron_job_spec(job_id="model-job")
    job.request = job.request.model_copy(
        update={"model_slot_override": selection},
    )
    provider = SimpleNamespace(
        all_models=lambda: [SimpleNamespace(id="chosen:v1")],
    )
    manager = MagicMock()
    manager.get_provider.return_value = provider
    monkeypatch.setattr(ProviderManager, "get_instance", lambda: manager)
    _patch_trace_storage(monkeypatch)
    await CronExecutor(
        workspace=workspace,
        channel_manager=AsyncMock(),
    ).execute(job)
    assert workspace.requests[0]["model_slot_override"] == selection
    # Only a job with a model of its own names the Harness it was checked
    # for, so that its chat cannot switch to another before the run starts.
    context = workspace.requests[0]["request_context"]
    assert context.get("expected_session_backend") == (
        "qwenpaw" if selection else None
    )
    manager.set_active_model.assert_not_called()
    if selection is None:
        manager.get_provider.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selection,exists",
    [
        ({"provider_id": "p", "model": "gone"}, True),
        ({"provider_id": "p", "model": "gone"}, False),
        ("invalid", True),
    ],
)
async def test_invalid_execution_model_fails_without_running(
    monkeypatch,
    selection,
    exists,
):
    from unittest.mock import MagicMock
    from qwenpaw.providers import ProviderManager

    workspace = _Workspace()
    job = make_cron_job_spec(job_id="model-job")
    job.request = job.request.model_copy(
        update={"model_slot_override": selection},
    )
    manager = MagicMock()
    manager.get_provider.return_value = (
        SimpleNamespace(all_models=lambda: []) if exists else None
    )
    monkeypatch.setattr(ProviderManager, "get_instance", lambda: manager)
    finalize = _patch_trace_storage(monkeypatch)
    with pytest.raises(ValueError, match="[Mm]odel"):
        await CronExecutor(
            workspace=workspace,
            channel_manager=AsyncMock(),
        ).execute(job)
    assert not workspace.requests
    assert finalize.call_args.kwargs["status"] == "error"


@pytest.mark.asyncio
async def test_default_clears_nested_override_without_changing_job(
    monkeypatch,
):
    workspace = _Workspace()
    job = make_cron_job_spec(job_id="default-job")
    nested = {"model_slot_override": {"provider_id": "old", "model": "old"}}
    job.request = job.request.model_copy(
        update={
            "model_slot_override": None,
            "request_context": nested,
        },
    )
    _patch_trace_storage(monkeypatch)
    await CronExecutor(
        workspace=workspace,
        channel_manager=AsyncMock(),
    ).execute(job)
    assert (
        "model_slot_override" not in workspace.requests[0]["request_context"]
    )
    assert job.request.request_context == nested


@pytest.mark.asyncio
@pytest.mark.parametrize("chosen", [None, "codex"])
async def test_external_backend_does_not_silently_ignore_model(
    monkeypatch,
    chosen,
):
    """The Agent's, or the one that a user's chat chose when the job shares
    that chat."""
    from unittest.mock import MagicMock
    from qwenpaw.providers import ProviderManager

    workspace = _Workspace()
    if chosen:
        chat = ChatSpec(
            session_id="console:u1",
            user_id="u1",
            meta={"runtime_context": {"backend": chosen}},
        )
        workspace.chat_manager = AsyncMock()
        workspace.chat_manager.get_or_create_chat.return_value = chat
        workspace.chat_manager.get_chat.return_value = chat
    else:
        workspace.config = SimpleNamespace(backend="external")
    job = make_cron_job_spec(job_id="external-job")
    job.request = job.request.model_copy(
        update={
            "model_slot_override": {"provider_id": "p", "model": "m"},
        },
    )
    manager = MagicMock()
    manager.get_provider.return_value = SimpleNamespace(
        all_models=lambda: [SimpleNamespace(id="m")],
    )
    monkeypatch.setattr(ProviderManager, "get_instance", lambda: manager)
    _patch_trace_storage(monkeypatch)
    with pytest.raises(ValueError, match="select Default"):
        await CronExecutor(
            workspace=workspace,
            channel_manager=AsyncMock(),
        ).execute(job)
    assert not workspace.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("started", [False, True])
async def test_failed_run_preserves_active_chat_usage(monkeypatch, started):
    from qwenpaw.loop.gates.limits import TokenBudgetGate
    from qwenpaw.token_usage.model_wrapper import TokenRecordingModelWrapper

    chat_usage = {"total_tokens": 10}

    class BrokenWorkspace(_Workspace):
        async def stream_query(self, request):
            session_id = request.session_id
            assert (
                TokenRecordingModelWrapper.peek_usage_for_session(
                    session_id,
                )
                is None
            )
            if started:
                TokenRecordingModelWrapper._usage_buffer()[session_id] = {
                    "total_tokens": 2,
                }
                assert TokenBudgetGate._current_usage()["total_tokens"] == 2
                yield "partial"
            raise RuntimeError("cron failed")

    workspace = BrokenWorkspace()
    job = make_cron_job_spec(job_id="broken-job")
    job.runtime.share_session = True
    session_id = job.dispatch.target.session_id
    monkeypatch.setattr(
        "qwenpaw.app.agent_context.get_current_session_id",
        lambda: session_id,
    )
    monkeypatch.setitem(
        TokenRecordingModelWrapper._usage_by_session,
        session_id,
        chat_usage,
    )
    _patch_trace_storage(monkeypatch)

    with pytest.raises(RuntimeError, match="cron failed"):
        await CronExecutor(
            workspace=workspace,
            channel_manager=AsyncMock(),
        ).execute(job)

    assert TokenBudgetGate._current_usage() == chat_usage
