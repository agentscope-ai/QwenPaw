"""允许知识治理管理员删除用户组，不增加文档读取或自助授权权限。"""

import re

from alembic import op
import sqlalchemy as sa

revision = "0033_knowledge_groups_crud"
down_revision = "0032_knowledge_chat_inspection"
branch_labels = None
depends_on = None


def _schema() -> str:
    schema = op.get_bind().execute(sa.text("SELECT current_schema()")).scalar_one()
    if not isinstance(schema, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise RuntimeError("invalid_database_schema")
    return f'"{schema}"'


def _has_runtime() -> bool:
    return bool(
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')"
            )
        )
        .scalar_one()
    )


def upgrade() -> None:
    schema = _schema()
    op.execute(
        f"CREATE POLICY knowledge_space_delete ON {schema}.knowledge_groups FOR DELETE "
        f"USING ({schema}.knowledge_can_open_organization())"
    )
    if _has_runtime():
        op.execute(f"GRANT DELETE ON {schema}.knowledge_groups TO qwenpaw_runtime")


def downgrade() -> None:
    schema = _schema()
    if _has_runtime():
        op.execute(f"REVOKE DELETE ON {schema}.knowledge_groups FROM qwenpaw_runtime")
    op.execute(f"DROP POLICY knowledge_space_delete ON {schema}.knowledge_groups")
