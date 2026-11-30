"""记录进入会话上下文的受权知识版本，读取时核验当前授权。"""

import re

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID


revision = "0029_knowledge_dependencies"
down_revision = "0028_knowledge_personal_shares"
branch_labels = None
depends_on = None


_TABLE = "knowledge_conversation_dependencies"
_ARTIFACTS = "user_agent_artifacts"


def upgrade() -> None:
    conn = op.get_bind()
    schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise RuntimeError("invalid_database_schema")
    prefix = f'"{schema}".'
    actor = f"{prefix}qwenpaw_current_user_id()"
    op.create_table(
        _TABLE,
        # A generated document can outlive a physically purged source chat.
        sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("knowledge_owner_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("version_id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("conversation_id", "owner_user_id", "source", "version_id"),
        sa.CheckConstraint(
            "(source='shared' AND knowledge_owner_user_id IS NOT NULL) OR source='enterprise'",
            name="ck_knowledge_dependency_source",
        ),
    )
    # 被撤回、替换或删除的知识仍保留依赖记录，历史访问因此继续校验失败。
    op.execute(f"ALTER TABLE {prefix}{_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {prefix}{_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(f"""
        CREATE POLICY conversation_dependency_read ON {prefix}{_TABLE} FOR SELECT
        USING (owner_user_id={actor} OR EXISTS (
            SELECT 1 FROM {prefix}conversations c WHERE c.id = {_TABLE}.conversation_id
            AND c.owner_user_id = {_TABLE}.owner_user_id
        ))
    """)
    op.add_column(_ARTIFACTS, sa.Column("knowledge_source_conversation_id", UUID(as_uuid=True)))
    op.execute(f"""
        CREATE FUNCTION {prefix}preserve_artifact_knowledge_origin() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $fn$
        BEGIN
            IF TG_OP='INSERT' THEN
                NEW.knowledge_source_conversation_id := NEW.conversation_id;
            ELSE
                NEW.knowledge_source_conversation_id := COALESCE(
                    OLD.knowledge_source_conversation_id, OLD.conversation_id, NEW.conversation_id
                );
            END IF;
            RETURN NEW;
        END
        $fn$
    """)
    op.execute(f"""
        CREATE TRIGGER preserve_artifact_knowledge_origin
        BEFORE INSERT OR UPDATE OF conversation_id, knowledge_source_conversation_id ON {prefix}{_ARTIFACTS}
        FOR EACH ROW EXECUTE FUNCTION {prefix}preserve_artifact_knowledge_origin()
    """)
    op.execute(f"""
        CREATE POLICY conversation_dependency_insert ON {prefix}{_TABLE} FOR INSERT
        WITH CHECK (owner_user_id={actor} AND EXISTS (
            SELECT 1 FROM {prefix}conversations c WHERE c.id={_TABLE}.conversation_id
            AND c.owner_user_id={actor} AND (c.private_library_used OR {_TABLE}.source='enterprise')
        ))
    """)
    op.execute(f"""
        CREATE FUNCTION {prefix}knowledge_enterprise_conversation_audience(target_chat_id uuid, candidate_id uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $fn$
            SELECT EXISTS (
                SELECT 1 FROM {prefix}conversations c
                WHERE c.id=target_chat_id AND c.owner_user_id={actor} AND c.status<>'deleted'
            ) AND NOT EXISTS (
                SELECT 1 FROM (
                    SELECT cm.user_id FROM {prefix}conversation_members cm
                    WHERE cm.conversation_id=target_chat_id AND cm.role='viewer'
                    UNION SELECT candidate_id WHERE candidate_id IS NOT NULL
                ) audience WHERE NOT EXISTS (
                    SELECT 1 FROM {prefix}enterprise_knowledge_memberships membership
                    JOIN {prefix}users u ON u.id=membership.user_id AND u.status='active'
                    WHERE membership.user_id=audience.user_id AND membership.enabled
                )
            )
        $fn$
    """)
    helper = f"{prefix}knowledge_enterprise_conversation_audience(uuid,uuid)"
    op.execute(f"REVOKE ALL ON FUNCTION {helper} FROM PUBLIC")
    if conn.execute(sa.text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')")).scalar_one():
        op.execute(f"GRANT SELECT, INSERT ON {prefix}{_TABLE} TO qwenpaw_runtime")
        op.execute(f"GRANT EXECUTE ON FUNCTION {helper} TO qwenpaw_runtime")


def downgrade() -> None:
    op.execute("SET LOCAL row_security = off")
    if op.get_bind().execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {_TABLE})")).scalar_one():
        raise RuntimeError("knowledge_dependencies_prevent_downgrade")
    op.execute("SET LOCAL row_security = DEFAULT")
    op.execute(f"DROP TRIGGER preserve_artifact_knowledge_origin ON {_ARTIFACTS}")
    op.execute("DROP FUNCTION preserve_artifact_knowledge_origin()")
    op.drop_column(_ARTIFACTS, "knowledge_source_conversation_id")
    op.execute("DROP FUNCTION knowledge_enterprise_conversation_audience(uuid,uuid)")
    op.drop_table(_TABLE)
