"""隔离数据库验证企业组资格的动态继承、显式撤权和旧权限兼容。"""

import asyncio
from io import BytesIO
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text

from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeError
from qwenpaw.knowledge_base.spaces import KnowledgeSpaceError
from qwenpaw.persistence.database import set_request_user
from test_enterprise_member_deletion import member_runtime  # noqa: F401

REVISION = "0035_enterprise_group_membership"
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _upgrade(runtime):
    await asyncio.to_thread(command.upgrade, runtime.config, REVISION)


async def _new_user(runtime, label="用户组成员"):
    user = uuid4()
    async with runtime.sessions.begin() as session:
        await session.execute(
            text(
                f"INSERT INTO {runtime.db}.users "
                "(id,username,display_name,password_hash,platform_role,status) "
                "VALUES(:id,:name,:label,'test','member','active')"
            ),
            {"id": user, "name": str(user), "label": label},
        )
    return user


async def _as_user(runtime, actor_id, statement, **params):
    async with runtime.runtime_sessions() as session:
        await set_request_user(session, actor_id)
        return (await session.execute(text(statement), params)).scalar_one()


async def _role(runtime, user):
    return await _as_user(
        runtime, user, f"SELECT {runtime.db}.qwenpaw_enterprise_knowledge_role()"
    )


async def _member(runtime, user):
    return next(
        row
        for row in await runtime.service.members(runtime.manager)
        if str(row["user_id"]) == str(user)
    )


async def _group(runtime, name, *users):
    group = await runtime.service.spaces.create_group(runtime.manager, name)
    for user in users:
        await runtime.service.spaces.set_group_member(
            runtime.manager, group["id"], user, enabled=True
        )
    return group["id"]


async def _revoke_group(runtime, group):
    grants = await runtime.service.group_grants(runtime.manager)
    grant = next(row for row in grants["items"] if str(row["group_id"]) == str(group))
    await runtime.service.revoke_group_grant(
        runtime.manager, group, expected_version=grant["state_version"]
    )


async def test_dynamic_membership_preserves_history_and_active_account_gate(
    member_runtime,
):
    r = member_runtime
    await _upgrade(r)
    user = await _new_user(r, "继承成员")
    later = await _new_user(r, "后续入组成员")
    group = await _group(r, "动态团队", user)
    assert await _role(r, user) is None
    assert (await r.service.membership(r.manager))["can_manage_group_membership"]
    details = await r.service.spaces.group_members(r.manager, group)
    assert details["items"][0]["display_name"] == "继承成员"
    with pytest.raises(KnowledgeSpaceError):
        await r.service.spaces.group_members(r.member, group)

    grant = await r.service.set_group_grant(r.manager, group)
    assert grant["role"] == "member"
    assert await _role(r, user) == "member"
    row = await _member(r, user)
    assert row["direct_grant"] is False
    assert row["effective_role"] == "member"
    assert {str(source["id"]) for source in row["source_groups"]} == {str(group)}
    assert await _as_user(
        r,
        r.manager,
        f"SELECT EXISTS(SELECT 1 FROM {r.db}.knowledge_active_member_ids() m(id) WHERE id=:user)",
        user=user,
    )

    await r.service.spaces.set_group_member(r.manager, group, later, enabled=True)
    assert await _role(r, later) == "member"
    with pytest.raises(EnterpriseKnowledgeError, match="member_state_changed"):
        await r.service.revoke_group_grant(
            r.manager, group, expected_version=grant["state_version"]
        )
    async with r.sessions.begin() as session:
        await session.execute(
            text(f"UPDATE {r.db}.users SET status='disabled' WHERE id=:user"),
            {"user": later},
        )
    assert await _role(r, later) is None
    inactive = await _member(r, later)
    assert inactive["status"] == "inactive_account"
    assert inactive["can_delete"] is False
    assert inactive["can_restore"] is False
    async with r.sessions.begin() as session:
        await session.execute(
            text(f"UPDATE {r.db}.users SET status='active' WHERE id=:user"),
            {"user": later},
        )
    assert await _role(r, later) == "member"

    await r.service.spaces.set_group_member(r.manager, group, user, enabled=False)
    assert await _role(r, user) is None
    assert not await _as_user(
        r,
        r.manager,
        f"SELECT EXISTS(SELECT 1 FROM {r.db}.knowledge_active_member_ids() m(id) WHERE id=:user)",
        user=user,
    )
    assert (
        await _as_user(
            r,
            r.manager,
            f"SELECT {r.db}.knowledge_member_label(:user)",
            user=user,
        )
        == "继承成员"
    )
    assert (await _member(r, user))["effective_role"] is None
    assert (await _member(r, user))["can_delete"] is True
    await r.service.spaces.set_group_member(r.manager, group, user, enabled=True)
    assert await _role(r, user) == "member"
    await _revoke_group(r, group)
    assert await _role(r, user) is None
    assert await _role(r, later) is None


async def test_multiple_groups_and_direct_grants_are_independent(member_runtime):
    r = member_runtime
    await _upgrade(r)
    user = await _new_user(r)
    first = await _group(r, "第一团队", user, r.member)
    second = await _group(r, "第二团队", user)
    await r.service.set_group_grant(r.manager, first)
    await r.service.set_group_grant(r.manager, second)
    assert len((await _member(r, user))["source_groups"]) == 2

    r.revoked.clear()
    await _revoke_group(r, first)
    assert r.revoked == []
    assert await _role(r, user) == "member"
    assert await _role(r, r.member) == "member"
    assert (await _member(r, r.member))["direct_grant"] is True
    await _revoke_group(r, second)
    assert r.revoked == [user]
    assert await _role(r, user) is None
    assert await _role(r, r.member) == "member"

    await r.service.set_group_grant(r.manager, second)
    state = await _member(r, user)
    await r.service.assign(
        r.manager,
        user,
        "manager",
        mode="edit",
        expected_version=state["state_version"],
    )
    assert (await _member(r, user))["direct_grant"] is True
    r.revoked.clear()
    await _revoke_group(r, second)
    assert r.revoked == []
    assert await _role(r, user) == "manager"
    assert await _role(r, r.manager) == "manager"


async def test_pause_delete_and_restore_do_not_resurrect_or_pin_group_permissions(
    member_runtime,
):
    r = member_runtime
    await _upgrade(r)
    user = await _new_user(r)
    group = await _group(r, "可暂停团队", user)
    await r.service.set_group_grant(r.manager, group)
    await r.service.assign(r.manager, user, None)
    assert (await _member(r, user))["paused"] is True
    assert await _role(r, user) is None
    await r.service.spaces.set_group_member(r.manager, group, user, enabled=False)
    await r.service.spaces.set_group_member(r.manager, group, user, enabled=True)
    assert await _role(r, user) is None
    await _revoke_group(r, group)
    state = await _member(r, user)
    assert state["can_restore"] is False
    with pytest.raises(EnterpriseKnowledgeError, match="member_source_unavailable"):
        await r.service.assign(
            r.manager,
            user,
            "member",
            mode="restore",
            expected_version=state["state_version"],
        )
    await r.service.set_group_grant(r.manager, group)
    assert await _role(r, user) is None
    state = await _member(r, user)
    await r.service.assign(
        r.manager,
        user,
        "member",
        mode="restore",
        expected_version=state["state_version"],
    )
    assert await _role(r, user) == "member"
    assert (await _member(r, user))["direct_grant"] is False
    await _revoke_group(r, group)
    assert await _role(r, user) is None

    # 退出最后一个授权组之后可以删除历史台账；再次入组不能清掉删除墓碑。
    await r.service.delete_member_record(r.manager, user)
    assert await r.scalar(
        f"SELECT deleted_at IS NOT NULL AND NOT enabled FROM {r.db}.enterprise_knowledge_memberships WHERE user_id=:user",
        user=user,
    )
    await r.service.spaces.set_group_member(r.manager, group, user, enabled=True)
    await r.service.set_group_grant(r.manager, group)
    assert await _role(r, user) is None
    assert not any(
        str(row["user_id"]) == str(user) for row in await r.service.members(r.manager)
    )


async def test_losing_group_eligibility_revokes_documents_and_conversation_sharing(
    member_runtime,
):
    r = member_runtime
    await _upgrade(r)
    user = await _new_user(r, "资料使用者")
    group = await _group(r, "资料团队", user)
    await r.service.set_group_grant(r.manager, group)
    space = await r.service.spaces.create_space(
        r.manager, name="共享资料库", allow_download=True
    )
    await r.service.spaces.set_member(
        r.manager, space["id"], None, "group", group, role="viewer"
    )
    document = await r.service.upload(
        r.manager,
        filename="动态资料.md",
        source=BytesIO(b"group-scoped document"),
        limit=1024,
        space_id=space["id"],
    )
    await r.service.set_published(r.manager, document["id"], published=True)
    version = (await r.service.document(user, document["id"]))["version_id"]
    assert (await r.service.resolve_document(user, document["id"], action="download"))[
        1
    ].exists()
    assert await _as_user(
        r,
        user,
        f"SELECT {r.db}.knowledge_can_access_version(:version,'reference')",
        version=version,
    )

    agent, chat, personal = uuid4(), uuid4(), uuid4()
    async with r.sessions.begin() as session:
        await session.execute(
            text(
                f"INSERT INTO {r.db}.agents(id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key) "
                "VALUES(:agent,:owner,'历史智能体','active','private','inherited',:key)"
            ),
            {"agent": agent, "owner": r.manager, "key": str(agent)},
        )
        await session.execute(
            text(
                f"INSERT INTO {r.db}.conversations(id,agent_id,owner_user_id,title,status) "
                "VALUES(:chat,:agent,:owner,'历史知识对话','active')"
            ),
            {"chat": chat, "agent": agent, "owner": r.manager},
        )
        await session.execute(
            text(
                f"INSERT INTO {r.db}.knowledge_conversation_dependencies(conversation_id,owner_user_id,source,version_id) "
                "VALUES(:chat,:owner,'enterprise',:version)"
            ),
            {"chat": chat, "owner": r.manager, "version": version},
        )
        await session.execute(
            text(
                f"INSERT INTO {r.db}.user_library_documents(id,owner_user_id,agent_id,relative_path,name,media_type,size,sha256) "
                "VALUES(:id,:owner,:agent,'private.md','个人资料','text/plain',4,:digest)"
            ),
            {"id": personal, "owner": user, "agent": agent, "digest": "c" * 64},
        )
    assert await _as_user(
        r,
        r.manager,
        f"SELECT {r.db}.knowledge_enterprise_conversation_audience(:chat,:candidate)",
        chat=chat,
        candidate=user,
    )
    await _revoke_group(r, group)
    with pytest.raises(EnterpriseKnowledgeError):
        await r.service.resolve_document(user, document["id"], action="download")
    assert not await _as_user(
        r,
        user,
        f"SELECT {r.db}.knowledge_can_access_version(:version,'reference')",
        version=version,
    )
    assert not await _as_user(
        r,
        r.manager,
        f"SELECT {r.db}.knowledge_enterprise_conversation_audience(:chat,:candidate)",
        chat=chat,
        candidate=user,
    )
    for table, identity in (
        ("users", user),
        ("user_library_documents", personal),
        ("agents", agent),
        ("conversations", chat),
        ("enterprise_knowledge_documents", document["id"]),
    ):
        assert (
            await r.scalar(
                f"SELECT count(*) FROM {r.db}.{table} WHERE id=:id", id=identity
            )
            == 1
        )
    assert (
        await _as_user(
            r,
            user,
            f"SELECT count(*) FROM {r.db}.user_library_documents WHERE id=:id",
            id=personal,
        )
        == 1
    )


async def test_group_governance_does_not_allow_self_grant_or_stale_member_updates(
    member_runtime,
):
    r = member_runtime
    await _upgrade(r)
    user = await _new_user(r)
    group = await _group(r, "受权团队", user)
    grant = await r.service.set_group_grant(r.manager, group)
    for actor in (r.member, r.platform_admin):
        with pytest.raises(EnterpriseKnowledgeError):
            await r.service.set_group_grant(actor, group)
    with pytest.raises(EnterpriseKnowledgeError, match="member_state_changed"):
        await r.service.set_group_grant(r.manager, group)
    await r.service.set_group_grant(
        r.manager, group, expected_version=grant["state_version"]
    )

    space = await r.service.spaces.create_space(r.target, name="其他人的受限库")
    await r.service.spaces.set_member(
        r.target, space["id"], None, "group", group, role="viewer"
    )
    with pytest.raises(KnowledgeSpaceError):
        await r.service.spaces.set_group_member(
            r.manager, group, r.manager, enabled=True
        )
    with pytest.raises(KnowledgeSpaceError):
        await r.service.spaces.set_group_member(
            r.manager, group, r.member, enabled=True
        )
    assert (
        await _as_user(
            r,
            r.manager,
            f"SELECT {r.db}.knowledge_space_role(:space,NULL)",
            space=space["id"],
        )
        is None
    )

    old = await _member(r, user)
    await r.service.assign(r.manager, user, None)
    with pytest.raises(EnterpriseKnowledgeError, match="member_state_changed"):
        await r.service.assign(
            r.manager,
            user,
            "manager",
            mode="edit",
            expected_version=old["state_version"],
        )
    assert await _role(r, user) is None
    await r.service.delete_member_record(r.manager, user)
    with pytest.raises(EnterpriseKnowledgeError, match="member_state_changed"):
        await r.service.assign(
            r.manager,
            user,
            "member",
            mode="restore",
            expected_version=old["state_version"],
        )
    with pytest.raises(EnterpriseKnowledgeError, match="last_manager"):
        await r.service.assign(r.manager, r.manager, None)


async def test_legacy_revisions_preserve_direct_roles_and_feature_gate_downgrade(
    member_runtime,
):
    r = member_runtime
    assert not (await r.service.membership(r.manager))["can_manage_group_membership"]
    await asyncio.to_thread(
        command.upgrade, r.config, "0034_enterprise_member_deletion"
    )
    assert not (await r.service.membership(r.manager))["can_manage_group_membership"]
    old_group = await _group(r, "旧版用户组", r.target)
    with pytest.raises(EnterpriseKnowledgeError):
        await r.service.set_group_grant(r.manager, old_group)
    await r.service.assign(r.manager, r.target, None)
    await _upgrade(r)
    for user in (r.manager, r.member, r.target):
        assert (await _member(r, user))["direct_grant"] is True
    assert await _role(r, r.manager) == "manager"
    assert await _role(r, r.member) == "member"
    assert await _role(r, r.target) is None
    await r.service.set_group_grant(r.manager, old_group)
    assert await _role(r, r.target) is None
    user = await _new_user(r)
    await r.service.spaces.set_group_member(r.manager, old_group, user, enabled=True)
    assert await _role(r, user) == "member"
    with pytest.raises(RuntimeError, match="prevents?_downgrade"):
        await asyncio.to_thread(
            command.downgrade, r.config, "0034_enterprise_member_deletion"
        )


async def test_group_candidates_respect_schema_scope_and_existing_members(
    member_runtime,
):
    r = member_runtime
    user = await _new_user(r, "候选成员")
    group = await _group(r, "候选团队")
    await asyncio.to_thread(
        command.upgrade, r.config, "0034_enterprise_member_deletion"
    )
    assert await r.service.spaces.group_candidates(r.manager, group, "候选") == []
    await _upgrade(r)
    candidates = await r.service.spaces.group_candidates(r.manager, group, "候选")
    assert [row["user_id"] for row in candidates] == [user]
    own = await r.service.spaces.group_candidates(r.manager, group, "企业管理员")
    assert [row["user_id"] for row in own] == [r.manager]
    await r.service.spaces.set_group_member(r.manager, group, user, enabled=True)
    assert await r.service.spaces.group_candidates(r.manager, group, "候选") == []
    assert await _role(r, user) is None
    with pytest.raises(KnowledgeSpaceError):
        await r.service.spaces.group_candidates(r.member, group, "候选")

    restricted = await _group(r, "关联受限库")
    space = await r.service.spaces.create_space(r.target, name="他人的资料库")
    await r.service.spaces.set_member(
        r.target, space["id"], None, "group", restricted, role="viewer"
    )
    assert await r.service.spaces.group_candidates(r.manager, restricted, "候选") == []


async def test_revoked_state_function_never_falls_back_to_direct_membership(
    member_runtime,
):
    r = member_runtime
    await _upgrade(r)
    user = await _new_user(r)
    group = await _group(r, "可撤销团队", user)
    await r.service.set_group_grant(r.manager, group)
    await _revoke_group(r, group)
    assert (await _member(r, user))["direct_grant"] is False
    assert await _role(r, user) is None
    async with r.sessions.begin() as session:
        await session.execute(
            text(
                f"REVOKE EXECUTE ON FUNCTION {r.db}.knowledge_enterprise_member_state(uuid) FROM qwenpaw_runtime"
            )
        )
    assert not (await r.service.membership(r.manager))["can_manage_group_membership"]
    with pytest.raises(EnterpriseKnowledgeError, match="group_membership_unavailable"):
        await r.service.members(r.manager)
    assert await _role(r, user) is None
    async with r.sessions.begin() as session:
        await session.execute(
            text(
                f"GRANT EXECUTE ON FUNCTION {r.db}.knowledge_enterprise_member_state(uuid) TO qwenpaw_runtime"
            )
        )
    state = await _member(r, user)
    assert state["direct_grant"] is False
    assert state["enabled"] is False
