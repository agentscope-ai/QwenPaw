"""持续按组授予企业成员资格，保留直接授权和显式暂停语义。"""

import re

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0035_enterprise_group_membership"
down_revision = "0034_enterprise_member_deletion"
branch_labels = None
depends_on = None


def _schema() -> str:
    schema = (
        op.get_bind().execute(sa.text("SELECT current_schema()")).scalar_one()
    )
    if not isinstance(schema, str) or not re.fullmatch(
        r"[a-z][a-z0-9_]{0,62}", schema
    ):
        raise RuntimeError("invalid_database_schema")
    return f'"{schema}".'


def _replace_definition(definition: str, old: str, new: str) -> str:
    if definition.count(old) != 1:
        raise RuntimeError(
            "enterprise_membership_function_definition_mismatch"
        )
    return definition.replace(old, new, 1)


def _group_eligibility(p: str, *, platform_users: bool) -> None:
    target = (
        f"{p}knowledge_active_recipient(target_user)"
        if platform_users
        else f"{p}_knowledge_org_role(target_user) IS NOT NULL"
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {p}knowledge_group_can_grant(target_group uuid,target_user uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        SELECT {p}knowledge_can_open_organization() AND {target}
          AND (target_user<>{p}qwenpaw_current_user_id() OR NOT {p}_knowledge_group_used(target_group))
          AND NOT EXISTS (
            SELECT 1 FROM (
              SELECT space_id FROM {p}knowledge_space_group_grants WHERE group_id=target_group
              UNION SELECT space_id FROM {p}knowledge_folder_group_grants WHERE group_id=target_group
            ) consumers WHERE {p}_knowledge_actor_space_rank({p}qwenpaw_current_user_id(),consumers.space_id)<>4
          )
        $fn$
    """
    )


def upgrade() -> None:
    p = _schema()
    op.add_column(
        "enterprise_knowledge_memberships",
        sa.Column(
            "direct_grant",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.create_check_constraint(
        "ck_enterprise_manager_direct",
        "enterprise_knowledge_memberships",
        "role<>'manager' OR direct_grant",
    )
    op.create_table(
        "enterprise_knowledge_group_grants",
        sa.Column(
            "group_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_groups.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "granted_by",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.execute(
        f"ALTER TABLE {p}enterprise_knowledge_group_grants ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        f"ALTER TABLE {p}enterprise_knowledge_group_grants FORCE ROW LEVEL SECURITY"
    )
    op.execute(
        f"CREATE POLICY enterprise_group_owner_internal ON {p}enterprise_knowledge_group_grants "
        "TO CURRENT_USER USING (true) WITH CHECK (true)"
    )
    op.execute(
        f"CREATE POLICY enterprise_group_govern ON {p}enterprise_knowledge_group_grants "
        f"USING ({p}knowledge_can_open_organization()) WITH CHECK ({p}knowledge_can_open_organization())"
    )
    op.execute(
        f"""
        CREATE FUNCTION {p}_knowledge_lock_enterprise_group_grant() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        BEGIN
          PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
          IF {p}qwenpaw_current_user_id() IS NOT NULL AND NOT {p}knowledge_can_open_organization() THEN
            RAISE EXCEPTION 'enterprise_group_membership_forbidden' USING ERRCODE='42501';
          END IF;
          IF TG_OP='DELETE' THEN RETURN OLD; END IF;
          RETURN NEW;
        END $fn$
    """
    )
    op.execute(
        f"CREATE TRIGGER enterprise_group_lock BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {p}enterprise_knowledge_group_grants FOR EACH ROW "
        f"EXECUTE FUNCTION {p}_knowledge_lock_enterprise_group_grant()"
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {p}_knowledge_org_role(subject_id uuid) RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        SELECT CASE WHEN m.direct_grant THEN m.role WHEN EXISTS (
          SELECT 1 FROM {p}knowledge_group_members gm JOIN {p}enterprise_knowledge_group_grants g
            ON g.group_id=gm.group_id WHERE gm.user_id=subject_id
        ) THEN 'member' END
        FROM {p}enterprise_knowledge_memberships m JOIN {p}users u ON u.id=m.user_id
        WHERE m.user_id=subject_id AND m.enabled AND m.deleted_at IS NULL AND u.status='active'
        $fn$
    """
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {p}qwenpaw_enterprise_knowledge_role() RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        SELECT {p}_knowledge_org_role({p}qwenpaw_current_user_id()) $fn$
    """
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {p}knowledge_active_member_ids() RETURNS SETOF uuid
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        SELECT m.user_id FROM {p}enterprise_knowledge_memberships m
        WHERE {p}_knowledge_org_role(m.user_id) IS NOT NULL
          AND {p}_knowledge_org_role({p}qwenpaw_current_user_id()) IS NOT NULL $fn$
    """
    )
    op.execute(
        f"""
        CREATE FUNCTION {p}_knowledge_ensure_group_member_identity() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        BEGIN
          PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
          INSERT INTO {p}enterprise_knowledge_memberships(user_id,role,direct_grant,assigned_by)
          SELECT gm.user_id,'member',false,{p}qwenpaw_current_user_id()
          FROM {p}knowledge_group_members gm JOIN {p}enterprise_knowledge_group_grants g ON g.group_id=gm.group_id
          WHERE gm.group_id=NEW.group_id
          ON CONFLICT(user_id) DO NOTHING;
          RETURN NULL;
        END $fn$
    """
    )
    for table in (
        "knowledge_group_members",
        "enterprise_knowledge_group_grants",
    ):
        op.execute(
            f"CREATE TRIGGER enterprise_group_identity AFTER INSERT ON {p}{table} "
            f"FOR EACH ROW EXECUTE FUNCTION {p}_knowledge_ensure_group_member_identity()"
        )
    op.execute(
        f"CREATE TRIGGER knowledge_change_stamp AFTER INSERT OR UPDATE OR DELETE ON {p}enterprise_knowledge_group_grants "
        f"FOR EACH ROW EXECUTE FUNCTION {p}_knowledge_change_stamp()"
    )
    # 直接授权沿用旧入口，但必须明确写入 direct_grant，不能保留继承台账的 false。
    definition = (
        op.get_bind()
        .execute(
            sa.text("SELECT pg_get_functiondef(to_regprocedure(:signature))"),
            {
                "signature": f"{p}qwenpaw_enterprise_knowledge_assign(uuid,text)"
            },
        )
        .scalar_one()
    )
    definition = _replace_definition(
        definition, "deleted_at=NULL", "deleted_at=NULL,direct_grant=true"
    )
    op.execute(definition)
    definition = (
        op.get_bind()
        .execute(
            sa.text("SELECT pg_get_functiondef(to_regprocedure(:signature))"),
            {"signature": f"{p}knowledge_delete_enterprise_member(uuid)"},
        )
        .scalar_one()
    )
    definition = _replace_definition(
        definition,
        "IF subject.enabled THEN",
        f"IF subject.enabled AND (subject.direct_grant OR EXISTS (SELECT 1 FROM {p}knowledge_group_members gm "
        f"JOIN {p}enterprise_knowledge_group_grants g ON g.group_id=gm.group_id WHERE gm.user_id=target)) THEN",
    )
    definition = _replace_definition(
        definition,
        "SET deleted_at=now()",
        "SET enabled=false,deleted_at=now()",
    )
    op.execute(definition)
    op.execute(
        f"""
        CREATE FUNCTION {p}knowledge_restore_enterprise_member(target uuid) RETURNS text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        DECLARE subject {p}enterprise_knowledge_memberships%ROWTYPE;
        BEGIN
          PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
          LOCK TABLE {p}enterprise_knowledge_memberships IN SHARE ROW EXCLUSIVE MODE;
          IF NOT {p}knowledge_can_open_organization() THEN RETURN 'forbidden'; END IF;
          SELECT * INTO subject FROM {p}enterprise_knowledge_memberships WHERE user_id=target FOR UPDATE;
          IF NOT FOUND OR subject.deleted_at IS NOT NULL OR subject.enabled THEN RETURN 'member_state_changed'; END IF;
          IF NOT {p}knowledge_active_recipient(target) THEN RETURN 'member_not_found'; END IF;
          IF NOT subject.direct_grant AND NOT EXISTS (
            SELECT 1 FROM {p}knowledge_group_members gm JOIN {p}enterprise_knowledge_group_grants g
              ON g.group_id=gm.group_id WHERE gm.user_id=target
          ) THEN RETURN 'member_source_unavailable'; END IF;
          UPDATE {p}enterprise_knowledge_memberships SET enabled=true,updated_at=now(),
            assigned_by={p}qwenpaw_current_user_id() WHERE user_id=target;
          RETURN 'ok';
        END $fn$
    """
    )
    op.execute(
        f"""
        CREATE FUNCTION {p}knowledge_enterprise_member_state(target uuid) RETURNS jsonb
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        SELECT to_jsonb(m) || jsonb_build_object(
          'display_name',coalesce(nullif(u.display_name,''),u.username),'account_active',u.status='active',
          'effective_role',{p}_knowledge_org_role(m.user_id),'source_groups',coalesce((
            SELECT jsonb_agg(jsonb_build_object('id',g.id,'name',g.name) ORDER BY g.id)
            FROM {p}knowledge_group_members gm JOIN {p}enterprise_knowledge_group_grants a ON a.group_id=gm.group_id
            JOIN {p}knowledge_groups g ON g.id=a.group_id WHERE gm.user_id=m.user_id
          ),'[]'::jsonb))
        FROM {p}enterprise_knowledge_memberships m JOIN {p}users u ON u.id=m.user_id
        WHERE m.user_id=target AND {p}knowledge_can_open_organization()
        $fn$
    """
    )
    _group_eligibility(p, platform_users=True)
    # 仅企业治理者可读取指定现存用户组的身份，不授予 users 表查询权限。
    op.execute(
        f"""
        CREATE FUNCTION {p}knowledge_group_member_snapshot(target_group uuid)
        RETURNS TABLE(user_id uuid,display_name text,account_active boolean,role text,
          enabled boolean,deleted_at timestamptz,updated_at timestamptz,created_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        SELECT u.id,coalesce(nullif(u.display_name,''),u.username)::text,u.status='active',
          m.role::text,m.enabled,m.deleted_at,m.updated_at,gm.created_at
        FROM {p}knowledge_groups g
        JOIN {p}knowledge_group_members gm ON gm.group_id=g.id
        JOIN {p}users u ON u.id=gm.user_id
        LEFT JOIN {p}enterprise_knowledge_memberships m ON m.user_id=u.id
        WHERE g.id=target_group AND {p}knowledge_can_open_organization()
        ORDER BY gm.created_at,u.id
        $fn$
    """
    )
    runtime = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')"
            )
        )
        .scalar_one()
    )
    for signature in (
        "knowledge_group_member_snapshot(uuid)",
        "knowledge_restore_enterprise_member(uuid)",
        "knowledge_enterprise_member_state(uuid)",
        "_knowledge_ensure_group_member_identity()",
        "_knowledge_lock_enterprise_group_grant()",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {p}{signature} FROM PUBLIC")
        if runtime and not signature.startswith("_"):
            op.execute(
                f"GRANT EXECUTE ON FUNCTION {p}{signature} TO qwenpaw_runtime"
            )
    if runtime:
        op.execute(
            f"GRANT SELECT,INSERT,DELETE ON {p}enterprise_knowledge_group_grants TO qwenpaw_runtime"
        )


def downgrade() -> None:
    p = _schema()
    # 继承身份台账绝不能在降级后变成旧版的永久直接授权。
    if (
        op.get_bind()
        .execute(
            sa.text(
                f"""
        SELECT EXISTS(SELECT 1 FROM {p}enterprise_knowledge_group_grants)
        OR EXISTS(SELECT 1 FROM {p}enterprise_knowledge_memberships WHERE NOT direct_grant)
        OR EXISTS(SELECT 1 FROM {p}knowledge_group_members gm
        LEFT JOIN {p}enterprise_knowledge_memberships m ON m.user_id=gm.user_id
        WHERE m.user_id IS NULL)
    """
            )
        )
        .scalar_one()
    ):
        raise RuntimeError("enterprise_group_membership_prevents_downgrade")
    for table in (
        "knowledge_group_members",
        "enterprise_knowledge_group_grants",
    ):
        op.execute(f"DROP TRIGGER enterprise_group_identity ON {p}{table}")
    for signature in (
        "knowledge_group_member_snapshot(uuid)",
        "knowledge_restore_enterprise_member(uuid)",
        "knowledge_enterprise_member_state(uuid)",
        "_knowledge_ensure_group_member_identity()",
    ):
        op.execute(f"DROP FUNCTION {p}{signature}")
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {p}_knowledge_org_role(subject_id uuid) RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        SELECT m.role FROM {p}enterprise_knowledge_memberships m JOIN {p}users u ON u.id=m.user_id
        WHERE m.user_id=subject_id AND m.enabled AND u.status='active' $fn$
    """
    )
    definition = (
        op.get_bind()
        .execute(
            sa.text("SELECT pg_get_functiondef(to_regprocedure(:signature))"),
            {
                "signature": f"{p}qwenpaw_enterprise_knowledge_assign(uuid,text)"
            },
        )
        .scalar_one()
    )
    op.execute(
        _replace_definition(
            definition, "deleted_at=NULL,direct_grant=true", "deleted_at=NULL"
        )
    )
    definition = (
        op.get_bind()
        .execute(
            sa.text("SELECT pg_get_functiondef(to_regprocedure(:signature))"),
            {"signature": f"{p}knowledge_delete_enterprise_member(uuid)"},
        )
        .scalar_one()
    )
    definition = _replace_definition(
        definition,
        f"IF subject.enabled AND (subject.direct_grant OR EXISTS (SELECT 1 FROM {p}knowledge_group_members gm "
        f"JOIN {p}enterprise_knowledge_group_grants g ON g.group_id=gm.group_id WHERE gm.user_id=target)) THEN",
        "IF subject.enabled THEN",
    )
    definition = _replace_definition(
        definition,
        "SET enabled=false,deleted_at=now()",
        "SET deleted_at=now()",
    )
    op.execute(definition)
    _group_eligibility(p, platform_users=False)
    op.drop_table("enterprise_knowledge_group_grants")
    op.execute(f"DROP FUNCTION {p}_knowledge_lock_enterprise_group_grant()")
    op.drop_constraint(
        "ck_enterprise_manager_direct", "enterprise_knowledge_memberships"
    )
    op.drop_column("enterprise_knowledge_memberships", "direct_grant")
