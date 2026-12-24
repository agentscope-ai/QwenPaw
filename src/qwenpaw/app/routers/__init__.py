# -*- coding: utf-8 -*-
"""API routers."""

from fastapi import APIRouter

from .agents import router as agents_router
from .config import router as config_router
from .chatgpt import router as chatgpt_router
from .providers import router as providers_router
from .market import router as market_router
from .skills import router as skills_router
from .skills_stream import router as skills_stream_router
from .workspace import router as workspace_router
from .envs import router as envs_router
from .mcp import router as mcp_router
from .mcp_oauth import router as mcp_oauth_router
from .mcp_plugin import router as mcp_plugin_router
from .tools import router as tools_router
from ..crons.api import router as cron_router
from ..chats.api import router as runner_router
from .console import router as console_router
from .fork import router as fork_router
from .token_usage import router as token_usage_router
from .avatars import router as avatars_router
from .agent_stats import router as agent_stats_router
from .auth import router as auth_router
from .messages import router as messages_router
from .files import router as files_router
from .settings import router as settings_router
from .plugins import router as plugins_router
from .frontend_plugin import router as frontend_plugin_router
from .backup import router as backup_router
from .git import router as git_router
from .project_directory import router as project_directory_router
from .access_control import router as access_control_router
from .mail_access_control import router as mail_access_control_router
from .provider_oauth import router as provider_oauth_router
from .pawapps import router as pawapps_router
from .checkpoints import router as checkpoints_router
from .community import router as community_router
from .community_connection import router as community_connection_router
from .community_report import router as community_report_router
from .terminal import router as terminal_router
from .remote_access import router as remote_access_router

router = APIRouter()

# FastAPI prepares included routers as it reaches them during matching.
# Keep the Console's initial requests together, starting with authentication.
router.include_router(auth_router)
router.include_router(config_router)
router.include_router(settings_router)
router.include_router(agents_router)
router.include_router(console_router)
router.include_router(runner_router)
router.include_router(avatars_router)
router.include_router(remote_access_router)
router.include_router(frontend_plugin_router)
router.include_router(workspace_router)
router.include_router(project_directory_router)
router.include_router(skills_router)
router.include_router(providers_router)

router.include_router(community_router)
router.include_router(community_connection_router)
router.include_router(community_report_router)
router.include_router(chatgpt_router)
router.include_router(fork_router)
router.include_router(cron_router)
router.include_router(mcp_oauth_router)
router.include_router(mcp_router)
router.include_router(mcp_plugin_router)
router.include_router(messages_router)
router.include_router(market_router)
router.include_router(skills_stream_router)
router.include_router(tools_router)
router.include_router(envs_router)
router.include_router(token_usage_router)
router.include_router(agent_stats_router)
router.include_router(files_router)
router.include_router(plugins_router)
router.include_router(backup_router)
router.include_router(git_router)
router.include_router(access_control_router)
router.include_router(mail_access_control_router)
router.include_router(provider_oauth_router)
router.include_router(pawapps_router)
router.include_router(checkpoints_router)
router.include_router(terminal_router)


def create_agent_scoped_router() -> APIRouter:
    """Create agent-scoped router that wraps existing routers.

    Returns:
        APIRouter with all routers mounted under /agents/{agentId}/
    """
    from .agent_scoped import create_agent_scoped_router as _create

    return _create()


__all__ = ["router", "create_agent_scoped_router"]
