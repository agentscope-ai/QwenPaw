# -*- coding: utf-8 -*-
"""Per-turn context exported to shell subprocesses.

Shell commands launched by ``execute_shell_command`` (for example skill
scripts) cannot read the in-process ContextVars that hold the current
agent, session, user and channel. Copy those values into the child
environment for each call so scripts can attribute their work without
the model having to pass them explicitly.

These environment variables are informational context for local scripts
only. They are not an authentication boundary: the model controls the
command it asks to run and can override environment variables in it.
"""

from __future__ import annotations

from typing import Optional


def get_shell_context_env() -> dict[str, str]:
    """Return the non-empty per-turn context as subprocess env vars."""
    from ...app.agent_context import (
        get_current_channel,
        get_current_session_id,
        get_current_user_id,
        peek_current_agent_id,
    )

    values: dict[str, Optional[str]] = {
        "QWENPAW_AGENT_ID": peek_current_agent_id(),
        "QWENPAW_SESSION_ID": get_current_session_id(),
        "QWENPAW_USER_ID": get_current_user_id(),
        "QWENPAW_CHANNEL": get_current_channel(),
    }
    return {
        env_key: str(value)
        for env_key, value in values.items()
        if value is not None and str(value) != ""
    }
