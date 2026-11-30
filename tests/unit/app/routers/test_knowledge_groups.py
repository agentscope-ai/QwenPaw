"""用户组管理 API 的兼容契约与错误边界。"""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qwenpaw.app.routers import knowledge_spaces
from qwenpaw.knowledge_base.spaces import KnowledgeSpaceError


@pytest.fixture
def groups_api(monkeypatch):
    actor, group = uuid4(), uuid4()
    service = AsyncMock()
    item = {
        "id": str(group),
        "name": "研发组",
        "member_count": 2,
        "created_at": "2026-11-30T00:00:00Z",
        "updated_at": "2026-11-30T00:00:00Z",
    }
    service.list_groups.return_value = {
        "items": [item],
        "can_manage": True,
        "can_delete": True,
    }
    service.get_group.return_value = item
    service.create_group.return_value = item
    service.update_group.return_value = item
    service.group_members.return_value = {"items": []}
    monkeypatch.setattr(knowledge_spaces, "_actor_id", lambda _request: actor)
    monkeypatch.setattr(knowledge_spaces, "_service", lambda: service)
    app = FastAPI()
    app.include_router(knowledge_spaces.router, prefix="/api")
    return TestClient(app), service, actor, group


def test_group_crud_and_legacy_member_contracts(groups_api):
    client, service, actor, group = groups_api
    base = "/api/knowledge-spaces/groups"
    assert client.get(base).json()["items"][0]["member_count"] == 2
    assert client.get(f"{base}/{group}").json()["name"] == "研发组"
    assert client.post(base, json={"name": "研发组"}).status_code == 201
    assert client.patch(f"{base}/{group}", json={"name": "技术组"}).status_code == 200
    assert client.get(f"{base}/{group}/members").json() == {"items": []}
    assert client.put(f"{base}/{group}/members/{actor}").status_code == 204
    assert client.delete(f"{base}/{group}/members/{actor}").status_code == 204
    assert client.delete(f"{base}/{group}").status_code == 204
    service.get_group.assert_awaited_once_with(actor, group)
    service.update_group.assert_awaited_once_with(actor, group, "技术组")
    service.delete_group.assert_awaited_once_with(actor, group)


@pytest.mark.parametrize(
    "operation,code,expected",
    [
        ("get_group", "forbidden", 403),
        ("update_group", "forbidden", 403),
        ("delete_group", "forbidden", 403),
        ("get_group", "group_not_found", 404),
        ("update_group", "duplicate_name", 409),
        ("delete_group", "group_delete_unavailable", 409),
    ],
)
def test_group_errors_do_not_report_success(groups_api, operation, code, expected):
    client, service, _actor, group = groups_api
    getattr(service, operation).side_effect = KnowledgeSpaceError(code)
    url = f"/api/knowledge-spaces/groups/{group}"
    if operation == "update_group":
        response = client.patch(url, json={"name": "研发组"})
    elif operation == "delete_group":
        response = client.delete(url)
    else:
        response = client.get(url)
    assert response.status_code == expected
    assert response.json()["detail"]


@pytest.mark.parametrize("name", ["", "名" * 129, None])
def test_group_name_schema_rejects_invalid_values(groups_api, name):
    client, service, _actor, group = groups_api
    assert (
        client.patch(
            f"/api/knowledge-spaces/groups/{group}", json={"name": name}
        ).status_code
        == 422
    )
    service.update_group.assert_not_awaited()
