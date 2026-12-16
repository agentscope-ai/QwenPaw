# -*- coding: utf-8 -*-
"""Search persisted conversation content through the real HTTP app."""

from pathlib import Path

import pytest

from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.schemas import Message, TextContent


@pytest.mark.integration
@pytest.mark.p1
def test_chat_search_content_pagination_and_agent_scope(app_server):
    """Unrelated titles still match body text within the selected agent."""
    agent_ids = ["search_http_alpha", "search_http_beta"]
    chats = []
    try:
        for agent_id in agent_ids:
            response = app_server.api_request(
                "POST",
                "/api/agents",
                json={"id": agent_id, "name": agent_id},
            )
            assert response.status_code == 201, app_server.logs_tail()
            workspace = Path(response.json()["workspace_dir"])
            for index in range(2):
                response = app_server.api_request(
                    "POST",
                    f"/api/agents/{agent_id}/chats",
                    json={
                        "name": f"Unrelated generated title {index}",
                        "session_id": f"search-http-{agent_id}-{index}",
                        "user_id": "search-user",
                        "channel": "console",
                    },
                )
                assert response.status_code == 200, app_server.logs_tail()
                chat = response.json()
                chats.append((agent_id, chat["id"]))
                with_catalog = TranscriptCatalog(
                    workspace,
                    recover_on_open=False,
                )
                try:
                    with_catalog.start_turn(
                        session_id=chat["session_id"],
                        user_id=chat["user_id"],
                        channel=chat["channel"],
                        turn_id=f"turn-{index}",
                    )
                    with_catalog.upsert_message(
                        session_id=chat["session_id"],
                        turn_id=f"turn-{index}",
                        message=Message(
                            id=f"message-{index}",
                            role="user",
                            content=[
                                TextContent(
                                    text="部署记录: retry-needle-731",
                                ),
                            ],
                        ).completed(),
                        ordinal=0,
                    )
                    with_catalog.finish_turn(
                        session_id=chat["session_id"],
                        turn_id=f"turn-{index}",
                        status="completed",
                    )
                finally:
                    with_catalog.close()

        alpha_ids = {
            chat_id for owner, chat_id in chats if owner == agent_ids[0]
        }
        pages = []
        for offset in (0, 1):
            response = app_server.api_request(
                "POST",
                "/api/chats/search",
                headers={"X-Agent-Id": agent_ids[0]},
                json={
                    "query": "RETRY-NEEDLE-731",
                    "limit": 1,
                    "offset": offset,
                },
            )
            assert response.status_code == 200, app_server.logs_tail()
            page = response.json()
            assert page["total"] == 2
            assert page["has_more"] is (offset == 0)
            assert page["partial"] is False
            assert len(page["results"]) == 1
            result = page["results"][0]
            assert result["role"] == "user"
            assert "retry-needle-731" in result["snippet"]
            pages.append(result["chat"]["id"])
        assert set(pages) == alpha_ids

        response = app_server.api_request(
            "POST",
            f"/api/agents/{agent_ids[1]}/chats/search",
            json={"query": "部署记录"},
        )
        assert response.status_code == 200, app_server.logs_tail()
        beta_ids = {
            chat_id for owner, chat_id in chats if owner == agent_ids[1]
        }
        assert {
            hit["chat"]["id"] for hit in response.json()["results"]
        } == beta_ids

        archived_id = pages[0]
        response = app_server.api_request(
            "POST",
            f"/api/agents/{agent_ids[0]}/chats/{archived_id}/archive",
        )
        assert response.status_code == 200, app_server.logs_tail()
        response = app_server.api_request(
            "POST",
            f"/api/agents/{agent_ids[0]}/chats/search",
            json={"query": "retry-needle-731"},
        )
        assert response.status_code == 200, app_server.logs_tail()
        assert [hit["chat"]["id"] for hit in response.json()["results"]] == [
            pages[1],
        ]
    finally:
        for agent_id in agent_ids:
            app_server.api_request("DELETE", f"/api/agents/{agent_id}")
