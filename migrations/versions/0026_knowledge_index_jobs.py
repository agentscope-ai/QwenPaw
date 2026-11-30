"""记录知识来源并持久调度可重建的个人知识索引。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0026_knowledge_index_jobs"
down_revision = "0025_knowledge_catalog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_library_documents", sa.Column("source_kind", sa.Text(), nullable=False, server_default="unknown"))
    op.add_column("user_library_documents", sa.Column("source_agent_key", sa.Text(), nullable=True))
    op.add_column("user_library_documents", sa.Column("source_conversation_id", UUID(as_uuid=True), nullable=True))
    op.create_check_constraint(
        "ck_user_library_source_kind", "user_library_documents",
        "source_kind IN ('uploaded', 'generated', 'unknown')",
    )
    # 调度表仅含不透明身份，不存储正文、文件名和物理路径。
    op.create_table(
        "knowledge_index_jobs",
        sa.Column("document_id", UUID(as_uuid=True), sa.ForeignKey("user_library_documents.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("claim", UUID(as_uuid=True), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("state IN ('pending','running','finished','failed')", name="ck_knowledge_index_job_state"),
    )
    op.create_index("ix_knowledge_index_jobs_dispatch", "knowledge_index_jobs", ["state", "lease_until", "updated_at"])
    schema = op.get_bind().execute(sa.text("SELECT current_schema()")).scalar_one()
    has_role = op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')")).scalar_one()
    if has_role:
        op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{schema}".knowledge_index_jobs TO qwenpaw_runtime')


def downgrade() -> None:
    has_source = op.get_bind().execute(sa.text(
        "SELECT EXISTS(SELECT 1 FROM user_library_documents WHERE source_kind<>'unknown')"
    )).scalar_one()
    if has_source:
        raise RuntimeError("knowledge_source_data_prevents_downgrade")
    op.drop_table("knowledge_index_jobs")
    op.drop_constraint("ck_user_library_source_kind", "user_library_documents", type_="check")
    for column in ("source_conversation_id", "source_agent_key", "source_kind"):
        op.drop_column("user_library_documents", column)
