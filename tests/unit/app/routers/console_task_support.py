# -*- coding: utf-8 -*-
"""Shared HTTP setup and input for Console background task tests."""

from typing import Any

from fastapi import FastAPI

from qwenpaw.app.routers import console

COMPLETED_SSE = (
    'data: {"object":"response","status":"completed","output":[]}\n\n'
)


def create_task_app(manager) -> FastAPI:
    app = FastAPI()
    app.state.multi_agent_manager = manager
    app.include_router(console.router, prefix="/api")
    return app


def chat_task_body(**extra: Any) -> dict[str, Any]:
    body = {
        "channel": "console",
        "user_id": "default",
        "session_id": "console:default",
        "input": [
            {
                "role": "user",
                "type": "message",
                "content": [{"type": "text", "text": "hello"}],
            },
        ],
    }
    body.update(extra)
    return body
