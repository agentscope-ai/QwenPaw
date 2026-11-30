"""为企业知识增加库、目录、授权和可验证的逐版本发布状态。"""

import re

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from qwenpaw.knowledge_base.space_schema import (
    install_access,
    install_legacy_owner_access,
    restore_legacy_access,
)

revision = "0030_knowledge_spaces"
down_revision = "0029_knowledge_dependencies"
branch_labels = None
depends_on = None

ORGANIZATION_ID = "00000000-0000-0000-0000-000000000001"
COMPAT_SPACE_ID = "00000000-0000-0000-0000-000000000002"
_DOCS = "enterprise_knowledge_documents"
_VERSIONS = "enterprise_knowledge_versions"


def _uuid(name, *, nullable=False, primary_key=False, default=None):
    return sa.Column(
        name,
        UUID(as_uuid=True),
        nullable=nullable,
        primary_key=primary_key,
        server_default=default,
    )


def _user(name, *, required=False, retained=False):
    return sa.Column(
        name,
        UUID(as_uuid=True),
        sa.ForeignKey(
            "users.id", ondelete="SET NULL" if retained else "CASCADE"
        ),
        nullable=not required,
    )


def _space_column(name="space_id", *, nullable=False):
    return sa.Column(
        name,
        UUID(as_uuid=True),
        sa.ForeignKey("knowledge_spaces.id", ondelete="CASCADE"),
        nullable=nullable,
    )


def _time(name="created_at", *, nullable=False):
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=None if nullable else sa.text("now()"),
    )


def _flag(name, default=True):
    return sa.Column(
        name,
        sa.Boolean(),
        nullable=False,
        server_default=sa.true() if default else sa.false(),
    )


def _policy_flags():
    return (
        _flag("allow_reference"),
        _flag("allow_download"),
        _flag("allow_export"),
        _flag("allow_reshare"),
    )


def _subject_table(table, *, is_folder, is_group):
    subject = "group_id" if is_group else "user_id"
    targets = ("space_id", "folder_id") if is_folder else ("space_id",)
    roles = "'viewer','contributor','editor'" + (
        "" if is_folder or is_group else ",'manager'"
    )
    folder_ref = (
        [
            _uuid("folder_id"),
            sa.ForeignKeyConstraint(
                ["space_id", "folder_id"],
                ["knowledge_folders.space_id", "knowledge_folders.id"],
                ondelete="CASCADE",
                deferrable=True,
                initially="DEFERRED",
            ),
        ]
        if is_folder
        else []
    )
    principal = (
        sa.Column(
            "group_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_groups.id", ondelete="CASCADE"),
            nullable=False,
        )
        if is_group
        else _user("user_id", required=True)
    )
    op.create_table(
        table,
        _space_column(),
        *folder_ref,
        principal,
        sa.Column("role", sa.Text(), nullable=False),
        _time(),
        sa.PrimaryKeyConstraint(*targets, subject),
        sa.CheckConstraint(f"role IN ({roles})", name=f"ck_{table}_role"),
    )
    op.create_index(f"ix_{table}_principal", table, [subject])


def _schema():
    value = (
        op.get_bind().execute(sa.text("SELECT current_schema()")).scalar_one()
    )
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-z][a-z0-9_]{0,62}", value
    ):
        raise RuntimeError("invalid_database_schema")
    return value


def upgrade():
    schema = _schema()
    install_legacy_owner_access(op, schema)
    op.create_table(
        "knowledge_organizations",
        _uuid("id", primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "creation_mode",
            sa.Text(),
            nullable=False,
            server_default="all_members",
        ),
        sa.Column(
            "access_revision",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        _time(),
        _time("updated_at"),
        sa.CheckConstraint(
            f"id='{ORGANIZATION_ID}'::uuid",
            name="ck_knowledge_organization_singleton",
        ),
        sa.CheckConstraint(
            "creation_mode IN ('all_members','selected')",
            name="ck_knowledge_organization_creation",
        ),
    )
    op.create_table(
        "knowledge_spaces",
        _uuid("id", primary_key=True),
        sa.Column(
            "organization_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_organizations.id"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        _user("owner_user_id", retained=True),
        sa.Column(
            "visibility",
            sa.Text(),
            nullable=False,
            server_default="restricted",
        ),
        sa.Column(
            "default_role",
            sa.Text(),
            nullable=False,
            server_default="contributor",
        ),
        *_policy_flags(),
        _flag("allow_access_request", False),
        _time("archived_at", nullable=True),
        _time(),
        _time("updated_at"),
        sa.CheckConstraint(
            "char_length(btrim(name)) BETWEEN 1 AND 128",
            name="ck_knowledge_space_name",
        ),
        sa.CheckConstraint(
            "visibility IN ('restricted','organization')",
            name="ck_knowledge_space_visibility",
        ),
        sa.CheckConstraint(
            "default_role IN ('viewer','contributor')",
            name="ck_knowledge_space_default_role",
        ),
    )
    op.create_table(
        "knowledge_groups",
        _uuid("id", primary_key=True),
        sa.Column(
            "organization_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_organizations.id"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        _user("created_by", retained=True),
        _time(),
        _time("updated_at"),
        sa.CheckConstraint(
            "char_length(btrim(name)) BETWEEN 1 AND 128",
            name="ck_knowledge_group_name",
        ),
    )
    op.create_unique_constraint(
        "uq_knowledge_group_name",
        "knowledge_groups",
        ["organization_id", "name"],
    )
    op.create_table(
        "knowledge_group_members",
        sa.Column(
            "group_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        _user("user_id", required=True),
        _time(),
        sa.PrimaryKeyConstraint("group_id", "user_id"),
    )
    op.create_index(
        "ix_knowledge_group_members_principal",
        "knowledge_group_members",
        ["user_id"],
    )
    op.create_table(
        "knowledge_space_creator_grants",
        _uuid("id", primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column(
            "organization_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_organizations.id"),
            nullable=False,
        ),
        _user("user_id"),
        sa.Column(
            "group_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_groups.id", ondelete="CASCADE"),
        ),
        _time(),
        sa.CheckConstraint(
            "(user_id IS NULL) <> (group_id IS NULL)",
            name="ck_knowledge_creator_principal",
        ),
        sa.UniqueConstraint("organization_id", "user_id"),
        sa.UniqueConstraint("organization_id", "group_id"),
    )
    op.create_table(
        "knowledge_folders",
        _uuid("id", primary_key=True),
        _space_column(),
        _uuid("parent_id", nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        _flag("restricted", False),
        *_policy_flags(),
        _time(),
        _time("updated_at"),
        sa.UniqueConstraint(
            "space_id", "id", name="uq_knowledge_folder_scoped_id"
        ),
        sa.ForeignKeyConstraint(
            ["space_id", "parent_id"],
            ["knowledge_folders.space_id", "knowledge_folders.id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.CheckConstraint(
            "char_length(btrim(name)) BETWEEN 1 AND 128",
            name="ck_knowledge_folder_name",
        ),
        sa.CheckConstraint(
            "id <> parent_id", name="ck_knowledge_folder_parent"
        ),
    )
    op.create_index(
        "ix_knowledge_folders_parent",
        "knowledge_folders",
        ["space_id", "parent_id"],
    )
    for is_folder, is_group in (
        (False, False),
        (False, True),
        (True, False),
        (True, True),
    ):
        prefix = "knowledge_folder" if is_folder else "knowledge_space"
        _subject_table(
            f"{prefix}_{'group_grants' if is_group else 'members'}",
            is_folder=is_folder,
            is_group=is_group,
        )
    op.create_table(
        "knowledge_space_access_requests",
        _uuid("id", primary_key=True),
        _space_column(),
        _user("requester_user_id", required=True),
        _user("decided_by", retained=True),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "status", sa.Text(), nullable=False, server_default="pending"
        ),
        _time(),
        _time("decided_at", nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','approved','rejected')",
            name="ck_knowledge_space_request_status",
        ),
    )
    op.create_index(
        "uq_knowledge_space_open_request",
        "knowledge_space_access_requests",
        ["space_id", "requester_user_id"],
        unique=True,
        postgresql_where=sa.text("status='pending'"),
    )
    op.create_table(
        "knowledge_space_audit_events",
        _uuid("id", primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column(
            "space_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_spaces.id", ondelete="SET NULL"),
        ),
        _user("actor_id", retained=True),
        _uuid("target_id", nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column(
            "details",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        _time(),
    )
    op.create_index(
        "ix_knowledge_space_audit_scope",
        "knowledge_space_audit_events",
        ["space_id", "created_at"],
    )
    op.create_table(
        "knowledge_enterprise_version_publications",
        _uuid("version_id", primary_key=True),
        _uuid("document_id"),
        _user("published_by", retained=True),
        _time("published_at"),
        _user("revoked_by", retained=True),
        _time("revoked_at", nullable=True),
        sa.Column(
            "evidence", sa.Text(), nullable=False, server_default="explicit"
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "version_id"],
            [f"{_VERSIONS}.document_id", f"{_VERSIONS}.id"],
            name="fk_knowledge_publication_version",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.CheckConstraint(
            "evidence IN ('legacy_current','explicit')",
            name="ck_knowledge_publication_evidence",
        ),
    )
    op.create_index(
        "ix_knowledge_publications_document",
        "knowledge_enterprise_version_publications",
        ["document_id"],
    )

    op.add_column(
        _DOCS,
        _uuid(
            "space_id",
            nullable=True,
            default=sa.text(f"'{COMPAT_SPACE_ID}'::uuid"),
        ),
    )
    op.add_column(_DOCS, _uuid("folder_id", nullable=True))
    op.add_column(_DOCS, _user("updated_by", retained=True))
    op.add_column(
        _DOCS,
        sa.Column(
            "source_kind", sa.Text(), nullable=False, server_default="unknown"
        ),
    )
    op.add_column(
        _DOCS,
        sa.Column(
            "source_type", sa.Text(), nullable=False, server_default="unknown"
        ),
    )
    op.add_column(_DOCS, sa.Column("source_agent_key", sa.Text()))
    op.add_column(_DOCS, _uuid("source_conversation_id", nullable=True))
    op.add_column(_VERSIONS, _user("created_by", retained=True))
    op.create_check_constraint(
        "ck_enterprise_document_source_kind",
        _DOCS,
        "source_kind IN ('uploaded','generated','unknown')",
    )
    op.execute(
        f"INSERT INTO knowledge_organizations (id,name) VALUES ('{ORGANIZATION_ID}','企业')"
    )
    op.execute(f"""
        INSERT INTO knowledge_spaces (id,organization_id,name,description,owner_user_id)
        VALUES ('{COMPAT_SPACE_ID}','{ORGANIZATION_ID}','原企业知识库','保留旧成员与原有文档', (
            SELECT m.user_id FROM enterprise_knowledge_memberships m JOIN users u ON u.id=m.user_id
            WHERE m.role='manager' AND m.enabled AND u.status='active' ORDER BY m.created_at,m.user_id LIMIT 1
        ))
    """)
    op.execute(f"""
        INSERT INTO knowledge_space_members (space_id,user_id,role,created_at)
        SELECT '{COMPAT_SPACE_ID}'::uuid,user_id,
               CASE role WHEN 'manager' THEN 'manager' ELSE 'contributor' END,created_at
        FROM enterprise_knowledge_memberships
    """)
    op.execute(
        f"UPDATE {_DOCS} SET space_id='{COMPAT_SPACE_ID}'::uuid WHERE space_id IS NULL"
    )
    op.execute(f"""
        INSERT INTO knowledge_enterprise_version_publications (version_id,document_id,evidence)
        SELECT current_version_id,id,'legacy_current' FROM {_DOCS} WHERE status='published'
    """)
    op.execute("SET CONSTRAINTS fk_knowledge_publication_version IMMEDIATE")
    op.execute("SET CONSTRAINTS fk_knowledge_publication_version DEFERRED")
    op.alter_column(_DOCS, "space_id", nullable=False)
    op.create_foreign_key(
        "fk_enterprise_document_space",
        _DOCS,
        "knowledge_spaces",
        ["space_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_enterprise_document_folder",
        _DOCS,
        "knowledge_folders",
        ["space_id", "folder_id"],
        ["space_id", "id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_index(
        "ix_enterprise_document_folder", _DOCS, ["space_id", "folder_id"]
    )
    install_access(op, schema, compat_space=COMPAT_SPACE_ID)


def downgrade():
    changed = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS(SELECT 1 FROM knowledge_organizations WHERE access_revision>0)"
            )
        )
        .scalar_one()
    )
    if changed:
        raise RuntimeError("knowledge_space_changes_prevent_downgrade")
    restore_legacy_access(op, _schema())
    op.drop_index("ix_enterprise_document_folder", table_name=_DOCS)
    for constraint, kind in (
        ("fk_enterprise_document_folder", "foreignkey"),
        ("fk_enterprise_document_space", "foreignkey"),
        ("ck_enterprise_document_source_kind", "check"),
    ):
        op.drop_constraint(constraint, _DOCS, type_=kind)
    for name in (
        "source_conversation_id",
        "source_agent_key",
        "source_kind",
        "source_type",
        "updated_by",
        "folder_id",
        "space_id",
    ):
        op.drop_column(_DOCS, name)
    op.drop_column(_VERSIONS, "created_by")
    for name in (
        "knowledge_enterprise_version_publications",
        "knowledge_space_audit_events",
        "knowledge_space_access_requests",
        "knowledge_folder_group_grants",
        "knowledge_folder_members",
        "knowledge_space_group_grants",
        "knowledge_space_members",
        "knowledge_folders",
        "knowledge_space_creator_grants",
        "knowledge_group_members",
        "knowledge_groups",
        "knowledge_spaces",
        "knowledge_organizations",
    ):
        op.drop_table(name)
