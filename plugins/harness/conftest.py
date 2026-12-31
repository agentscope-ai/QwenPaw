# -*- coding: utf-8 -*-
"""Continuation contract shared by the real external harness adapters."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from agentscope.message import Msg, TextBlock
from agentscope.state import AgentState

from qwenpaw.app.chats.session import DatabaseSession, SafeJSONSession
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.config.config import load_agent_config, save_agent_config
from qwenpaw.plugins.testing import PluginTestHost
from qwenpaw.schemas import AgentRequest


def _context_view(saved):
    return [
        (
            message["role"],
            [
                (block["type"], block.get("text"), block.get("data"))
                for block in message["content"]
            ],
        )
        for message in saved["agent"]["state"]["context"]
    ]


@pytest.fixture
def legacy_backend_continuation(tmp_path):
    async def exercise(provider, channel, verify_transport, seed_native=None):
        native = "550e8400-e29b-41d4-a716-446655440000"
        snapshot = {
            "agent": {
                "state": AgentState(
                    context=[
                        Msg(
                            id="old-user",
                            name="user",
                            role="user",
                            content=[TextBlock(text="Old prompt")],
                        ),
                        Msg(
                            id="old-answer",
                            name=provider,
                            role="assistant",
                            content=[TextBlock(text="Old answer")],
                        ),
                    ],
                ).model_dump(mode="json"),
            },
        }
        results = []
        async with PluginTestHost(tmp_path / "continuation-host") as host:
            package = Path(__file__).parent / provider
            assert (await host.install(package)).ok
            for migrated in (False, True):
                name = "migrated" if migrated else "json"
                workspace = await host._workspace(name)
                if channel == "console":
                    # A user opened this chat in the Console.
                    await workspace.chat_manager.get_or_create_chat(
                        "chat",
                        "alice",
                        channel,
                    )
                root = workspace.workspace_dir
                config = load_agent_config(name)
                config.backend = provider
                save_agent_config(name, config)
                source = root / "sessions"
                source.mkdir(exist_ok=True)
                (source / "alice_chat.json").write_text(json.dumps(snapshot))
                bindings = root / "harnesses"
                bindings.mkdir(exist_ok=True)
                key = json.dumps(["alice", channel, "chat"])
                (bindings / f"{provider}_sessions.json").write_text(
                    json.dumps({key: native}),
                )
                if seed_native is not None:
                    seed_native(root, native)
                services = workspace._service_manager.services
                if not migrated:
                    services["transcript_store"].close()
                    services["transcript_store"] = None
                    services["session"] = SafeJSONSession(str(source))
                    # Usage persistence was introduced with the DB session.
                    workspace.finalize_turn_usage = AsyncMock(
                        return_value=(None, None),
                    )
                traces = []
                for round_id in (1, 2):
                    request = AgentRequest(
                        session_id="chat",
                        user_id="alice",
                        input=[
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": f"continue {round_id}",
                                    },
                                ],
                            },
                        ],
                        **({"channel": channel} if channel else {}),
                    )
                    events = [
                        event
                        async for event in workspace.stream_query(request)
                    ]
                    assert events[-1].status == "completed", events[-1]
                    verify_transport(native)
                    saved = await workspace.session.get_session_state_dict(
                        "chat",
                        "alice",
                        channel,
                    )
                    view = _context_view(saved)
                    assert "Done" in str(view)
                    assert f"continue {round_id}" in str(view)
                    traces.append(view)
                    if migrated:
                        provider_state = (
                            workspace.transcript_store.read_provider_state(
                                session_id="chat",
                                user_id="alice",
                                channel=channel,
                            )
                        )
                        expected_binding = {
                            "provider": provider,
                            "external_session_id": native,
                        }
                        if provider == "codex" and channel == "console":
                            # The project is verified on resume. No original
                            # account can be inferred from a legacy mapping.
                            expected_binding["cwd"] = str(root)
                            expected_binding["namespace"] = None
                        assert provider_state["binding"] == expected_binding
                    await workspace.backend_runtime.close()
                    workspace._backend_runtime = None
                    if migrated:
                        services["transcript_store"].close()
                        services["transcript_store"] = TranscriptCatalog(root)
                        services["session"] = DatabaseSession(
                            catalog=services["transcript_store"],
                            legacy_save_dir=str(source),
                            backend_runtime=lambda: workspace.backend_runtime,
                        )
                    else:
                        services["session"] = SafeJSONSession(str(source))
                    reloaded = await workspace.session.get_session_state_dict(
                        "chat",
                        "alice",
                        channel,
                    )
                    assert _context_view(reloaded) == view
                results.append(traces)
        assert results[0] == results[1]

    return exercise
