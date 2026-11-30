# -*- coding: utf-8 -*-
"""API routers."""

from fastapi import APIRouter

from .agents import router as agents_router
from .config import router as config_router
from .local_models import router as local_models_router
from .providers import router as providers_router
from .model_governance import router as model_governance_router
from .skill_governance import router as skill_governance_router
from .market import router as market_router
from .skills import router as skills_router
from .skills_stream import router as skills_stream_router
from .workspace import router as workspace_router
from .envs import router as envs_router
from .mcp import router as mcp_router
from .mcp_oauth import router as mcp_oauth_router
from .tools import router as tools_router
from ..crons.api import router as cron_router
from ..chats.api import router as runner_router
from .console import router as console_router
from .fork import router as fork_router
from .token_usage import router as token_usage_router
from .agent_stats import router as agent_stats_router
from .auth import router as auth_router
from .me import router as me_router
from .admin_users import router as admin_users_router
from .agent_members import router as agent_members_router
from .channel_bindings import router as channel_bindings_router
from .messages import router as messages_router
from .files import router as files_router
from .settings import router as settings_router
from .plugins import router as plugins_router
from .frontend_plugin import router as frontend_plugin_router
from .backup import router as backup_router
from .plan import router as plan_router
from .user_input import router as user_input_router
from .runtime_status import router as runtime_status_router
from .slash import router as slash_router
from .git import router as git_router
from .project_directory import router as project_directory_router
from .access_control import router as access_control_router
from .provider_oauth import router as provider_oauth_router
from .pawapps import router as pawapps_router
from .harnesses import router as harnesses_router
from .checkpoints import router as checkpoints_router
from .attachments import router as attachments_router
from .personal_library import router as personal_library_router
from .personal_knowledge_folders import router as personal_knowledge_folders_router
from .enterprise_knowledge import router as enterprise_knowledge_router
from .knowledge_sharing import router as knowledge_sharing_router
from .knowledge_spaces import router as knowledge_spaces_router
from .artifacts import router as artifacts_router
from .shared_apps import router as shared_apps_router
from .agent_portability import router as agent_portability_router
from .migration import router as migration_router

router = APIRouter()

router.include_router(agents_router)
router.include_router(config_router)
router.include_router(console_router)
router.include_router(fork_router)
router.include_router(cron_router)
router.include_router(local_models_router)
router.include_router(mcp_oauth_router)
router.include_router(mcp_router)
router.include_router(messages_router)
router.include_router(providers_router)
router.include_router(model_governance_router)
router.include_router(skill_governance_router)
router.include_router(runner_router)
router.include_router(market_router)
router.include_router(skills_router)
router.include_router(skills_stream_router)
router.include_router(tools_router)
router.include_router(workspace_router)
router.include_router(envs_router)
router.include_router(token_usage_router)
router.include_router(agent_stats_router)
router.include_router(auth_router)
router.include_router(me_router)
router.include_router(admin_users_router)
router.include_router(agent_members_router)
router.include_router(channel_bindings_router)
router.include_router(files_router)
router.include_router(settings_router)
router.include_router(plugins_router)
router.include_router(frontend_plugin_router)
router.include_router(backup_router)
router.include_router(plan_router)
router.include_router(user_input_router)
router.include_router(runtime_status_router)
router.include_router(slash_router)
router.include_router(git_router)
router.include_router(project_directory_router)
router.include_router(access_control_router)
router.include_router(provider_oauth_router)
router.include_router(pawapps_router)
router.include_router(harnesses_router)
router.include_router(checkpoints_router)
router.include_router(attachments_router)
router.include_router(personal_library_router)
router.include_router(personal_knowledge_folders_router)
router.include_router(enterprise_knowledge_router)
router.include_router(knowledge_sharing_router)
router.include_router(knowledge_spaces_router)
router.include_router(artifacts_router)
router.include_router(shared_apps_router)
router.include_router(agent_portability_router)
router.include_router(migration_router)


def create_agent_scoped_router() -> APIRouter:
    """Create agent-scoped router that wraps existing routers.

    Returns:
        APIRouter with all routers mounted under /agents/{agentId}/
    """
    from .agent_scoped import create_agent_scoped_router as _create

    return _create()


__all__ = ["router", "create_agent_scoped_router"]
