"""企业知识库及独立的有效成员授权。"""

import re

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0027_enterprise_knowledge"
down_revision = "0026_knowledge_index_jobs"
branch_labels = None
depends_on = None

_MEMBERS = "enterprise_knowledge_memberships"
_OBJECTS = "enterprise_knowledge_objects"
_DOCUMENTS = "enterprise_knowledge_documents"
_VERSIONS = "enterprise_knowledge_versions"


def _time(name="created_at"):
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    )


def _security_functions(schema: str) -> None:
    prefix = f'"{schema}".'
    actor = f"{prefix}qwenpaw_current_user_id()"
    role = f"{prefix}qwenpaw_enterprise_knowledge_role()"
    members = prefix + _MEMBERS
    users = prefix + "users"
    op.execute(f"""
        CREATE FUNCTION {role} RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $fn$
            SELECT m.role FROM {members} m JOIN {users} u ON u.id = m.user_id
            WHERE m.user_id = {actor} AND m.enabled AND u.status = 'active'
        $fn$
    """)
    op.execute(f"""
        CREATE FUNCTION {prefix}qwenpaw_enterprise_knowledge_can_bootstrap() RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $fn$
            SELECT EXISTS (SELECT 1 FROM {users} WHERE id={actor} AND platform_role='admin' AND status='active')
              AND NOT EXISTS (SELECT 1 FROM {members} m JOIN {users} u ON u.id=m.user_id
                              WHERE m.role='manager' AND m.enabled AND u.status='active')
        $fn$
    """)
    op.execute(f"""
        CREATE FUNCTION {prefix}qwenpaw_enterprise_knowledge_assign(target uuid, requested text) RETURNS text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
        BEGIN
            LOCK TABLE {members} IN SHARE ROW EXCLUSIVE MODE;
            IF requested IS NOT NULL AND requested NOT IN ('member', 'manager') THEN
                RETURN 'invalid_role';
            END IF;
            IF {role} IS DISTINCT FROM 'manager' AND NOT (
                target = {actor} AND requested IS NOT DISTINCT FROM 'manager'
                AND {prefix}qwenpaw_enterprise_knowledge_can_bootstrap()
            ) THEN
                RETURN 'forbidden';
            END IF;
            IF requested IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM {users} WHERE id=target AND status='active'
            ) THEN
                RETURN 'member_not_found';
            END IF;
            IF requested IS DISTINCT FROM 'manager' AND EXISTS (
                SELECT 1 FROM {members} m WHERE m.user_id=target AND m.enabled AND m.role='manager'
            ) AND NOT EXISTS (
                SELECT 1 FROM {members} m JOIN {users} u ON u.id=m.user_id
                WHERE m.user_id<>target AND m.enabled AND m.role='manager' AND u.status='active'
            ) THEN
                RETURN 'last_manager';
            END IF;
            IF requested IS NULL THEN
                UPDATE {members} SET enabled=false, updated_at=now(), assigned_by={actor} WHERE user_id=target;
            ELSE
                INSERT INTO {members} (user_id, role, assigned_by) VALUES (target, requested, {actor})
                ON CONFLICT (user_id) DO UPDATE SET enabled=true, role=EXCLUDED.role,
                    assigned_by=EXCLUDED.assigned_by, updated_at=now();
            END IF;
            RETURN 'ok';
        END
        $fn$
    """)
    op.execute(f"""
        CREATE FUNCTION {prefix}knowledge_enterprise_can_read_version(versionid uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $fn$
            SELECT {role} IS NOT NULL AND EXISTS (
                SELECT 1 FROM {prefix}{_DOCUMENTS} WHERE status='published'
                AND current_version_id=versionid
            )
        $fn$
    """)


def _rls(schema: str, has_runtime: bool) -> None:
    prefix = f'"{schema}".'
    actor = f"{prefix}qwenpaw_current_user_id()"
    role = f"{prefix}qwenpaw_enterprise_knowledge_role()"
    privileges = {
        _MEMBERS: "SELECT",
        _OBJECTS: "INSERT",
        _DOCUMENTS: "SELECT, INSERT, UPDATE",
        _VERSIONS: "SELECT, INSERT",
    }
    for table, access in privileges.items():
        op.execute(f"ALTER TABLE {prefix}{table} ENABLE ROW LEVEL SECURITY")
        if table != _MEMBERS:
            # 成员关系由同表 SECURITY DEFINER 函数读取和更新。
            op.execute(f"ALTER TABLE {prefix}{table} FORCE ROW LEVEL SECURITY")
        if has_runtime:
            op.execute(
                f"GRANT {access} ON TABLE {prefix}{table} TO qwenpaw_runtime"
            )
    for helper in (
        "qwenpaw_enterprise_knowledge_role()",
        "qwenpaw_enterprise_knowledge_can_bootstrap()",
        "qwenpaw_enterprise_knowledge_assign(uuid, text)",
        "knowledge_enterprise_can_read_version(uuid)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {prefix}{helper} FROM PUBLIC")
        if has_runtime:
            op.execute(
                f"GRANT EXECUTE ON FUNCTION {prefix}{helper} TO qwenpaw_runtime"
            )
    op.execute(
        f"CREATE POLICY member_view ON {prefix}{_MEMBERS} FOR SELECT USING (user_id={actor} OR {role}='manager')"
    )
    op.execute(
        f"CREATE POLICY object_insert ON {prefix}{_OBJECTS} FOR INSERT WITH CHECK ({role} IS NOT NULL)"
    )
    op.execute(
        f"""CREATE POLICY document_view ON {prefix}{_DOCUMENTS} FOR SELECT USING (
        {role} IS NOT NULL AND (status='published' OR (status='draft' AND submitter_user_id={actor}) OR {role}='manager'))"""
    )
    op.execute(
        f"""CREATE POLICY document_submit ON {prefix}{_DOCUMENTS} FOR INSERT WITH CHECK (
        {role} IS NOT NULL AND submitter_user_id={actor} AND status='draft')"""
    )
    op.execute(
        f"""CREATE POLICY document_govern ON {prefix}{_DOCUMENTS} FOR UPDATE
        USING ({role}='manager') WITH CHECK ({role}='manager')"""
    )
    op.execute(
        f"""CREATE POLICY version_view ON {prefix}{_VERSIONS} FOR SELECT USING (EXISTS (
        SELECT 1 FROM {prefix}{_DOCUMENTS} d WHERE d.id={_VERSIONS}.document_id
        AND (d.current_version_id={_VERSIONS}.id OR {role}='manager')))"""
    )
    op.execute(
        f"""CREATE POLICY version_submit ON {prefix}{_VERSIONS} FOR INSERT WITH CHECK (EXISTS (
        SELECT 1 FROM {prefix}{_DOCUMENTS} d WHERE d.id={_VERSIONS}.document_id AND d.status='draft'
        AND d.submitter_user_id={actor}) OR {role}='manager')"""
    )


def upgrade() -> None:
    conn = op.get_bind()
    schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise RuntimeError("invalid_database_schema")
    has_runtime = conn.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')",
        )
    ).scalar_one()
    op.create_table(
        _MEMBERS,
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "assigned_by",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column(
            "enabled", sa.Boolean(), server_default=sa.true(), nullable=False
        ),
        _time(),
        _time("updated_at"),
        sa.CheckConstraint(
            "role IN ('member','manager')", name="ck_enterprise_knowledge_role"
        ),
    )
    op.create_table(
        _OBJECTS,
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        _time(),
        sa.PrimaryKeyConstraint("sha256", "size"),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$' AND size>=0",
            name="ck_enterprise_knowledge_digest",
        ),
    )
    op.create_table(
        _DOCUMENTS,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "submitter_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column("current_version_id", UUID(as_uuid=True), nullable=False),
        sa.Column("pending_version_id", UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
        _time(),
        _time("updated_at"),
        sa.CheckConstraint(
            "status IN ('draft','published','withdrawn')",
            name="ck_enterprise_knowledge_status",
        ),
    )
    op.create_table(
        _VERSIONS,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{_DOCUMENTS}.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False),
        _time(),
        sa.UniqueConstraint(
            "document_id",
            "id",
            name="uq_enterprise_knowledge_document_version",
        ),
        sa.ForeignKeyConstraint(
            ["sha256", "size"], [f"{_OBJECTS}.sha256", f"{_OBJECTS}.size"]
        ),
    )
    op.create_foreign_key(
        "fk_enterprise_knowledge_current_version",
        _DOCUMENTS,
        _VERSIONS,
        ["id", "current_version_id"],
        ["document_id", "id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_foreign_key(
        "fk_enterprise_knowledge_pending_version",
        _DOCUMENTS,
        _VERSIONS,
        ["id", "pending_version_id"],
        ["document_id", "id"],
        deferrable=True,
        initially="DEFERRED",
    )
    _security_functions(schema)
    _rls(schema, has_runtime)


def downgrade() -> None:
    op.execute("SET LOCAL row_security = off")
    if (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT EXISTS (SELECT 1 FROM {_MEMBERS}) OR EXISTS (SELECT 1 FROM {_OBJECTS}) OR EXISTS (SELECT 1 FROM {_DOCUMENTS})",
            )
        )
        .scalar_one()
    ):
        raise RuntimeError("enterprise_knowledge_data_prevents_downgrade")
    op.execute("SET LOCAL row_security = DEFAULT")
    op.execute("DROP FUNCTION knowledge_enterprise_can_read_version(uuid)")
    op.drop_constraint(
        "fk_enterprise_knowledge_pending_version",
        _DOCUMENTS,
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_enterprise_knowledge_current_version",
        _DOCUMENTS,
        type_="foreignkey",
    )
    for table in (_VERSIONS, _DOCUMENTS, _OBJECTS, _MEMBERS):
        op.drop_table(table)
    for helper in (
        "qwenpaw_enterprise_knowledge_assign(uuid, text)",
        "qwenpaw_enterprise_knowledge_can_bootstrap()",
        "qwenpaw_enterprise_knowledge_role()",
    ):
        op.execute(f"DROP FUNCTION {helper}")
