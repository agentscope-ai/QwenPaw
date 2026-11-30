"""定时任务输出沿用启动时授权快照，并复用现有完整授权服务。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from qwenpaw.access.agent_repository import AgentAccessRecord, AgentResourceRole
from qwenpaw.app.crons.executor import CronExecutor
from qwenpaw.app.crons.manager import CronManager
from qwenpaw.automation.grants import AutomationAuthorizationError, AutomationAuthorizationService
from qwenpaw.schemas import Event, RunStatus
from tests.isolation.test_automation_grants import FakeRepository, actor
from tests.unit.app.conftest import make_cron_job_spec


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [None, "agent", "owner", "grant", "new_grants", "new_config"])
async def test_manager_stops_delivery_when_running_authority_changes(monkeypatch, change):
    repository = FakeRepository()
    repository.append_history = AsyncMock(return_value=[])
    owner = uuid4()
    current = {"agent": True, "owner": True}

    async def resolve_access(subject, agent_key):
        assert subject.user_id == owner
        return AgentAccessRecord(
            agent_key=agent_key, owner_user_id=owner, role=AgentResourceRole.USER, status="active",
        ) if current["agent"] else None

    async def owner_active(subject):
        assert subject == owner
        return current["owner"]

    authorization = AutomationAuthorizationService(
        repository=repository, agent_key="shared-agent", access_resolver=resolve_access,
        account_active_resolver=owner_active, tool_names_provider=lambda: ["Read"],
    )
    spec = make_cron_job_spec(job_id=str(uuid4()), user_id=str(owner))
    created = await authorization.create(actor(owner), spec)
    preview = await authorization.preview(actor(owner), created.id)
    job = await authorization.authorize(
        actor(owner), created.id, config_version=preview.config_version,
        authorization_digest=preview.authorization_digest,
    )
    job.save_result_to_inbox = False

    class Workspace:
        agent_id = "shared-agent"
        chat_manager = None

        async def stream_query(self, _request):
            yield Event(object="message", status=RunStatus.Completed, data={"text": "before-change"})
            if change in current:
                current[change] = False
            elif change == "grant":
                await repository.revoke_authorization(job.id)
            elif change == "new_grants":
                repository.authorization[job.id]["grants"] = []
            elif change == "new_config":
                repository.jobs[job.id] = repository.jobs[job.id].model_copy(update={"config_version": 2})
                changed = await authorization.preview(actor(owner), job.id)
                await authorization.authorize(
                    actor(owner), job.id, config_version=changed.config_version,
                    authorization_digest=changed.authorization_digest,
                )
            yield Event(object="message", status=RunStatus.Completed, data={"text": "after-change"})

    for name in ("read_session_messages", "create_trace", "append_trace_from_session_delta", "finalize_trace"):
        monkeypatch.setattr(f"qwenpaw.app.crons.executor.{name}", AsyncMock(return_value=[]))
    monkeypatch.setattr(CronExecutor, "_require_safe_source_session", AsyncMock())
    monkeypatch.setattr("qwenpaw.app.crons.manager.append_inbox_event", AsyncMock())
    channel = AsyncMock()
    manager = CronManager(repo=repository, workspace=Workspace(), channel_manager=channel, authorization_service=authorization)
    if change:
        with pytest.raises(AutomationAuthorizationError):
            await manager._execute_once(job)
        assert channel.send_event.await_count == 1
        assert manager.get_state(job.id).last_status == "error"
    else:
        await manager._execute_once(job)
        assert channel.send_event.await_count == 2
        assert manager.get_state(job.id).last_status == "success"


@pytest.mark.asyncio
async def test_executor_rechecks_before_delayed_final_delivery(monkeypatch):
    permitted = True

    async def validate():
        if not permitted:
            raise AutomationAuthorizationError("automation_agent_access_revoked")

    class Workspace:
        chat_manager = None

        async def stream_query(self, _request):
            nonlocal permitted
            yield Event(object="message", status=RunStatus.Completed, data={"text": "must-not-deliver"})
            permitted = False

    for name in ("read_session_messages", "create_trace", "append_trace_from_session_delta", "finalize_trace"):
        monkeypatch.setattr(f"qwenpaw.app.crons.executor.{name}", AsyncMock(return_value=[]))
    monkeypatch.setattr(CronExecutor, "_require_safe_source_session", AsyncMock())
    job = make_cron_job_spec()
    job.dispatch.mode = "final"
    channel = AsyncMock()
    with pytest.raises(AutomationAuthorizationError):
        await CronExecutor(workspace=Workspace(), channel_manager=channel).execute(job, recheck_authorization=validate)
    channel.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_executor_rechecks_before_loading_context(monkeypatch):
    history = AsyncMock(return_value=[])
    monkeypatch.setattr("qwenpaw.app.crons.executor.read_session_messages", history)
    check = AsyncMock(side_effect=AutomationAuthorizationError("automation_owner_inactive"))
    channel = AsyncMock()
    with pytest.raises(AutomationAuthorizationError):
        await CronExecutor(workspace=SimpleNamespace(chat_manager=None), channel_manager=channel).execute(
            make_cron_job_spec(), recheck_authorization=check,
        )
    history.assert_not_awaited()
    channel.send_event.assert_not_awaited()
