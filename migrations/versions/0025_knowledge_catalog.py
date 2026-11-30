"""保留个人资料归属并新增知识文档、原件、版本与历史映射。"""

import re

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0025_knowledge_catalog"
down_revision = "0024_owner_history_durability"
branch_labels = None
depends_on = None

_LEGACY = "user_library_documents"
_OBJECTS = "knowledge_objects"
_DOCUMENTS = "knowledge_documents"
_VERSIONS = "knowledge_versions"
_MAPPINGS = "knowledge_legacy_library_mappings"


def _uuid(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, UUID(as_uuid=True), nullable=nullable)


def _timestamp(name: str) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _secure_tables() -> None:
    conn = op.get_bind()
    schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
    if not isinstance(schema, str) or not re.fullmatch(
        r"[a-z][a-z0-9_]{0,62}", schema
    ):
        raise RuntimeError("invalid_database_schema")
    runtime_role = conn.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'qwenpaw_runtime')",
        )
    ).scalar_one()
    owner = f'owner_user_id = "{schema}".qwenpaw_current_user_id()'
    for table in (_OBJECTS, _DOCUMENTS, _VERSIONS, _MAPPINGS):
        mutable = table in (_DOCUMENTS, _MAPPINGS)
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        op.execute(
            f'CREATE POLICY owner_read ON "{table}" FOR SELECT USING ({owner})'
        )
        op.execute(
            f'CREATE POLICY owner_insert ON "{table}" FOR INSERT WITH CHECK ({owner})'
        )
        if mutable:
            op.execute(
                f'CREATE POLICY owner_update ON "{table}" FOR UPDATE '
                f"USING ({owner}) WITH CHECK ({owner})",
            )
        if runtime_role:
            privileges = (
                "SELECT, INSERT, UPDATE" if mutable else "SELECT, INSERT"
            )
            op.execute(
                f'GRANT {privileges} ON TABLE "{schema}"."{table}" TO qwenpaw_runtime'
            )


def upgrade() -> None:
    # 历史 Agent ID 继续定位旧原件。个人资料的存续由账号决定。
    op.drop_constraint(
        "fk_user_library_documents_agent", _LEGACY, type_="foreignkey"
    )
    op.create_index(
        "ix_user_library_documents_owner_id", _LEGACY, ["owner_user_id", "id"]
    )
    op.add_column(
        "conversations",
        sa.Column(
            "private_library_used",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_table(
        _OBJECTS,
        sa.Column(
            "owner_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        _timestamp("created_at"),
        sa.PrimaryKeyConstraint("owner_user_id", "sha256", "size"),
        sa.CheckConstraint(
            "size >= 0 AND sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_knowledge_objects_fingerprint",
        ),
    )
    op.create_table(
        _DOCUMENTS,
        _uuid("id"),
        sa.Column(
            "owner_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.PrimaryKeyConstraint("owner_user_id", "id"),
    )
    op.create_table(
        _VERSIONS,
        _uuid("id"),
        _uuid("owner_user_id"),
        _uuid("document_id"),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False),
        _timestamp("created_at"),
        sa.PrimaryKeyConstraint("owner_user_id", "id"),
        sa.ForeignKeyConstraint(
            ["owner_user_id", "document_id"],
            [f"{_DOCUMENTS}.owner_user_id", f"{_DOCUMENTS}.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id", "sha256", "size"],
            [
                f"{_OBJECTS}.owner_user_id",
                f"{_OBJECTS}.sha256",
                f"{_OBJECTS}.size",
            ],
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    op.create_index(
        "ix_knowledge_versions_document",
        _VERSIONS,
        ["owner_user_id", "document_id"],
    )
    op.create_table(
        _MAPPINGS,
        sa.Column(
            "owner_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        _uuid("legacy_id"),
        _uuid("legacy_agent_id"),
        _uuid("version_id", nullable=True),
        sa.Column("legacy_relative_path", sa.Text(), nullable=False),
        _timestamp("legacy_updated_at"),
        sa.Column("status", sa.Text(), nullable=False),
        _timestamp("checked_at"),
        sa.PrimaryKeyConstraint("owner_user_id", "legacy_id"),
        sa.ForeignKeyConstraint(
            ["owner_user_id", "version_id"],
            [f"{_VERSIONS}.owner_user_id", f"{_VERSIONS}.id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.CheckConstraint(
            "status IN ('mapped', 'missing', 'unsafe', 'mismatch', 'unreadable', 'deleted') "
            "AND ((status = 'mapped') = (version_id IS NOT NULL))",
            name="ck_knowledge_legacy_library_mapping_status",
        ),
    )
    _secure_tables()


def downgrade() -> None:
    conn = op.get_bind()
    # 强制 RLS 下不能用被过滤的结果判断表为空。
    op.execute("SET LOCAL row_security = off")
    has_new_state = conn.execute(
        sa.text(
            f"SELECT EXISTS (SELECT 1 FROM {_OBJECTS}) "
            f"OR EXISTS (SELECT 1 FROM {_DOCUMENTS}) "
            f"OR EXISTS (SELECT 1 FROM {_MAPPINGS}) "
            "OR EXISTS (SELECT 1 FROM conversations WHERE private_library_used) "
            f"OR EXISTS (SELECT 1 FROM {_LEGACY} l "
            "WHERE NOT EXISTS (SELECT 1 FROM agents a WHERE a.id = l.agent_id))",
        )
    ).scalar_one()
    if has_new_state:
        raise RuntimeError("knowledge_catalog_data_prevents_downgrade")
    op.execute("SET LOCAL row_security = DEFAULT")
    for table in (_MAPPINGS, _VERSIONS, _DOCUMENTS, _OBJECTS):
        op.drop_table(table)
    op.drop_column("conversations", "private_library_used")
    op.drop_index("ix_user_library_documents_owner_id", table_name=_LEGACY)
    op.create_foreign_key(
        "fk_user_library_documents_agent",
        _LEGACY,
        "agents",
        ["agent_id"],
        ["id"],
        ondelete="CASCADE",
    )
