"""会话治理和共享读取都继承已登记的知识版本权限。"""

import re

import sqlalchemy as sa
from alembic import op

revision = "0032_knowledge_chat_inspection"
down_revision = "0031_personal_knowledge_folders"
branch_labels = None
depends_on = None

_REFERENCES = "_knowledge_chat_references_allowed"
_ADMIN = "knowledge_can_admin_inspect_conversation"
_READER = "knowledge_can_read_conversation_sources"
_CONTENT = "knowledge_can_read_conversation_content"
_DENIED = "knowledge_conversation_sources_denied"
_READ_POLICIES = (
    ("conversations", "id", "conversations_admin_inspect"),
    ("messages", "conversation_id", "messages_admin_inspect"),
)


def _schema() -> str:
    schema = (
        op.get_bind().execute(sa.text("SELECT current_schema()")).scalar_one()
    )
    if not isinstance(schema, str) or not re.fullmatch(
        r"[a-z][a-z0-9_]{0,62}", schema
    ):
        raise RuntimeError("invalid_database_schema")
    return f'"{schema}"'


def _create_functions(schema: str) -> None:
    actor = f"{schema}.qwenpaw_current_user_id()"
    active_admin = f"{schema}.qwenpaw_is_active_admin()"
    op.execute(f"""
        CREATE FUNCTION {schema}.{_REFERENCES}(target_chat uuid, target_owner uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog
        AS $body$
            SELECT NOT EXISTS (
                SELECT 1 FROM {schema}.knowledge_conversation_dependencies d
                WHERE d.conversation_id=target_chat AND d.owner_user_id=target_owner
                  AND NOT COALESCE(CASE d.source
                      WHEN 'enterprise' THEN {schema}.knowledge_enterprise_can_read_version(d.version_id)
                      WHEN 'shared' THEN target_owner={actor}
                           AND {schema}.knowledge_can_read_version(d.knowledge_owner_user_id,d.version_id)
                      ELSE false END,false)
            )
        $body$
    """)
    op.execute(f"""
        CREATE FUNCTION {schema}.{_ADMIN}(target_chat uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog
        AS $body$
            SELECT {active_admin} AND EXISTS (
                SELECT 1 FROM {schema}.conversations c
                JOIN {schema}.agents a ON a.id=c.agent_id AND a.status<>'deleted'
                WHERE c.id=target_chat AND c.status<>'deleted'
                    AND (c.owner_user_id={actor} OR NOT c.private_library_used)
                    AND {schema}.{_REFERENCES}(c.id,c.owner_user_id)
            )
        $body$
    """)
    op.execute(f"""
        CREATE FUNCTION {schema}.{_READER}(target_chat uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog
        AS $body$
            SELECT EXISTS (
                SELECT 1 FROM {schema}.conversations c WHERE c.id=target_chat AND (
                    c.owner_user_id={actor} OR (
                        c.status<>'deleted' AND NOT c.private_library_used
                        AND EXISTS (SELECT 1 FROM {schema}.users u WHERE u.id={actor} AND u.status='active')
                        AND ({active_admin} OR EXISTS (
                            SELECT 1 FROM {schema}.conversation_members m
                            WHERE m.conversation_id=c.id AND m.user_id={actor} AND m.role='viewer'
                        ))
                        AND {schema}.{_REFERENCES}(c.id,c.owner_user_id)
                    )
                )
            )
        $body$
    """)
    op.execute(f"""
        CREATE FUNCTION {schema}.{_CONTENT}(target_chat uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog
        AS $body$
            SELECT EXISTS (
                SELECT 1 FROM {schema}.conversations c WHERE c.id=target_chat AND (
                    CASE WHEN c.owner_user_id={actor}
                         THEN {schema}.{_REFERENCES}(c.id,c.owner_user_id)
                         ELSE {schema}.{_READER}(c.id) END
                )
            )
        $body$
    """)
    op.execute(f"""
        CREATE FUNCTION {schema}.{_DENIED}(target_chat uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog
        AS $body$
            SELECT EXISTS (
                SELECT 1 FROM {schema}.conversations c WHERE c.id=target_chat
                    AND (c.owner_user_id={actor} OR EXISTS (
                        SELECT 1 FROM {schema}.conversation_members m
                        WHERE m.conversation_id=c.id AND m.user_id={actor} AND m.role='viewer'
                    ))
                    AND NOT {schema}.{_CONTENT}(c.id)
            )
        $body$
    """)
    for signature in (
        f"{_REFERENCES}(uuid,uuid)",
        f"{_ADMIN}(uuid)",
        f"{_READER}(uuid)",
        f"{_CONTENT}(uuid)",
        f"{_DENIED}(uuid)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {schema}.{signature} FROM PUBLIC")
    runtime = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')"
            )
        )
        .scalar_one()
    )
    if runtime:
        for name in (_ADMIN, _READER, _CONTENT, _DENIED):
            op.execute(
                f"GRANT EXECUTE ON FUNCTION {schema}.{name}(uuid) TO qwenpaw_runtime"
            )


def upgrade() -> None:
    schema = _schema()
    _create_functions(schema)
    # SECURITY DEFINER 需要读取同一会话表。仅信任已持有迁移权限的函数所有者，
    # 避免策略重入，管理员 API 即使用该连接也仍显式调用完整的 admin 校验。
    migration_owner = (
        op.get_bind()
        .execute(sa.text("SELECT quote_literal(current_user::text)"))
        .scalar_one()
    )
    for table, chat_column, admin_policy in _READ_POLICIES:
        read_gate = _READER if table == "conversations" else _CONTENT
        own_row = (
            f"WHEN owner_user_id={schema}.qwenpaw_current_user_id() THEN true"
            if table == "conversations"
            else ""
        )
        op.execute(f"""
            ALTER POLICY {admin_policy} ON {schema}.{table}
            USING (CASE WHEN current_user={migration_owner} THEN false
                   ELSE {schema}.{_ADMIN}({chat_column}) END)
        """)
        op.execute(f"""
            CREATE POLICY knowledge_source_read ON {schema}.{table} AS RESTRICTIVE FOR SELECT
            USING (CASE WHEN current_user={migration_owner} THEN true
                   {own_row}
                   ELSE {schema}.{read_gate}({chat_column}) END)
        """)


def downgrade() -> None:
    schema = _schema()
    protected = (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT EXISTS(SELECT 1 FROM {schema}.conversations WHERE private_library_used) OR "
                f"EXISTS(SELECT 1 FROM {schema}.knowledge_conversation_dependencies)"
            )
        )
        .scalar_one()
    )
    if protected:
        raise RuntimeError("knowledge_chat_history_prevents_unsafe_downgrade")
    for table, _, admin_policy in _READ_POLICIES:
        # 保留旧版本需要的策略名字，并停用旧的无来源过滤诊断路径。
        op.execute(
            f"ALTER POLICY {admin_policy} ON {schema}.{table} USING (false)"
        )
        op.execute(f"DROP POLICY knowledge_source_read ON {schema}.{table}")
    for signature in (
        f"{_DENIED}(uuid)",
        f"{_CONTENT}(uuid)",
        f"{_READER}(uuid)",
        f"{_ADMIN}(uuid)",
        f"{_REFERENCES}(uuid,uuid)",
    ):
        op.execute(f"DROP FUNCTION {schema}.{signature}")
