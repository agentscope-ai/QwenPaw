"""个人知识按固定版本点名分享，可独立收回原件下载权。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0028_knowledge_personal_shares"
down_revision = "0027_enterprise_knowledge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_personal_shares",
        sa.Column("owner_user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", UUID(as_uuid=True), nullable=False),
        sa.Column("recipient_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version_id", UUID(as_uuid=True), nullable=False),
        sa.Column("allow_download", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("owner_user_id", "document_id", "recipient_user_id"),
        sa.ForeignKeyConstraint(["owner_user_id", "document_id"], ["knowledge_documents.owner_user_id", "knowledge_documents.id"]),
        sa.ForeignKeyConstraint(["owner_user_id", "version_id"], ["knowledge_versions.owner_user_id", "knowledge_versions.id"]),
        sa.CheckConstraint("owner_user_id<>recipient_user_id", name="ck_knowledge_share_recipient"),
    )
    schema = op.get_bind().execute(sa.text("SELECT current_schema()")).scalar_one()
    prefix = f'"{schema}"'
    actor = f"{prefix}.qwenpaw_current_user_id()"
    op.execute(f"""
        CREATE FUNCTION {prefix}.knowledge_active_recipient(target_user_id uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
        AS $kb$ SELECT EXISTS(SELECT 1 FROM {prefix}.users u WHERE u.id=target_user_id AND u.status='active')
          AND EXISTS(SELECT 1 FROM {prefix}.users u WHERE u.id={actor} AND u.status='active') $kb$
    """)
    op.execute(f"""
        CREATE FUNCTION {prefix}.knowledge_share_candidates(query_text text)
        RETURNS TABLE(user_id uuid, username text, display_name text)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
        AS $kb$
            SELECT u.id,u.username::text,u.display_name::text FROM {prefix}.users u
            WHERE u.status='active' AND u.id<>{actor}
            AND char_length(trim(query_text)) BETWEEN 2 AND 128
            AND (strpos(lower(u.username),lower(trim(query_text)))>0
                 OR strpos(lower(coalesce(u.display_name,'')),lower(trim(query_text)))>0
                 OR u.id::text=trim(query_text))
            AND {prefix}.knowledge_active_recipient(u.id)
            ORDER BY u.username,u.id LIMIT 20
        $kb$
    """)
    op.execute(f"""
        CREATE FUNCTION {prefix}.knowledge_can_read_version(target_owner_id uuid, target_version_id uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
        AS $kb$ SELECT EXISTS(
            SELECT 1 FROM {prefix}.knowledge_personal_shares s
            JOIN {prefix}.users u ON u.id=s.recipient_user_id AND u.status='active'
            JOIN {prefix}.users author ON author.id=s.owner_user_id AND author.status='active'
            JOIN {prefix}.user_library_documents d ON d.id=s.document_id AND d.owner_user_id=s.owner_user_id
            JOIN {prefix}.knowledge_legacy_library_mappings m ON m.legacy_id=d.id
                AND m.owner_user_id=d.owner_user_id AND m.status='mapped'
            WHERE s.owner_user_id=target_owner_id AND s.version_id=target_version_id
            AND s.recipient_user_id={actor} AND s.revoked_at IS NULL
        ) $kb$
    """)
    op.execute('ALTER TABLE knowledge_personal_shares ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE knowledge_personal_shares FORCE ROW LEVEL SECURITY')
    op.execute(f'CREATE POLICY shares_read ON knowledge_personal_shares FOR SELECT USING (owner_user_id={actor} OR recipient_user_id={actor})')
    for action in ("INSERT", "UPDATE"):
        using = f"USING (owner_user_id={actor}) " if action == "UPDATE" else ""
        op.execute(f'CREATE POLICY shares_{action.lower()} ON knowledge_personal_shares FOR {action} {using}WITH CHECK (owner_user_id={actor})')
    op.execute(f'CREATE POLICY shared_version_read ON knowledge_versions FOR SELECT USING ({prefix}.knowledge_can_read_version(owner_user_id,id))')
    has_role = op.get_bind().execute(sa.text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')")).scalar_one()
    if has_role:
        op.execute(f'GRANT SELECT,INSERT,UPDATE ON {prefix}.knowledge_personal_shares TO qwenpaw_runtime')


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT EXISTS(SELECT 1 FROM knowledge_personal_shares)")).scalar_one():
        raise RuntimeError("knowledge_shares_prevent_downgrade")
    schema = op.get_bind().execute(sa.text("SELECT current_schema()")).scalar_one()
    op.execute('DROP POLICY shared_version_read ON knowledge_versions')
    op.execute(f'DROP FUNCTION "{schema}".knowledge_can_read_version(uuid,uuid)')
    op.execute(f'DROP FUNCTION "{schema}".knowledge_active_recipient(uuid)')
    op.execute(f'DROP FUNCTION "{schema}".knowledge_share_candidates(text)')
    op.drop_table("knowledge_personal_shares")
