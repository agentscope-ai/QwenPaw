"""企业成员业务删除、授权清理与历史身份保留。"""

import re

from alembic import op
import sqlalchemy as sa

revision = "0034_enterprise_member_deletion"
down_revision = "0033_knowledge_groups_crud"
branch_labels = None
depends_on = None


def _schema() -> str:
    schema = op.get_bind().execute(sa.text("SELECT current_schema()")).scalar_one()
    if not isinstance(schema, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise RuntimeError("invalid_database_schema")
    return f'"{schema}".'


def _assign_function(p: str, *, deletion: bool) -> None:
    # 与知识授权修改统一按组织行、成员表的顺序加锁，初始化也遵守该顺序。
    reset = ", deleted_at=NULL" if deletion else ""
    org_lock = f"PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;"
    op.execute(f"""
        CREATE OR REPLACE FUNCTION {p}qwenpaw_enterprise_knowledge_assign(target uuid, requested text) RETURNS text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        BEGIN
            {org_lock}
            LOCK TABLE {p}enterprise_knowledge_memberships IN SHARE ROW EXCLUSIVE MODE;
            IF requested IS NOT NULL AND requested NOT IN ('member','manager') THEN RETURN 'invalid_role'; END IF;
            IF {p}qwenpaw_enterprise_knowledge_role() IS DISTINCT FROM 'manager' AND NOT (
                target={p}qwenpaw_current_user_id() AND requested IS NOT DISTINCT FROM 'manager'
                AND {p}qwenpaw_enterprise_knowledge_can_bootstrap()
            ) THEN RETURN 'forbidden'; END IF;
            IF requested IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM {p}users WHERE id=target AND status='active'
            ) THEN RETURN 'member_not_found'; END IF;
            IF requested IS DISTINCT FROM 'manager' AND EXISTS (
                SELECT 1 FROM {p}enterprise_knowledge_memberships WHERE user_id=target AND enabled AND role='manager'
            ) AND NOT EXISTS (
                SELECT 1 FROM {p}enterprise_knowledge_memberships m JOIN {p}users u ON u.id=m.user_id
                WHERE m.user_id<>target AND m.enabled AND m.role='manager' AND u.status='active'
            ) THEN RETURN 'last_manager'; END IF;
            IF requested IS NULL THEN
                UPDATE {p}enterprise_knowledge_memberships
                SET enabled=false,updated_at=now(),assigned_by={p}qwenpaw_current_user_id() WHERE user_id=target;
            ELSE
                INSERT INTO {p}enterprise_knowledge_memberships(user_id,role,assigned_by)
                VALUES(target,requested,{p}qwenpaw_current_user_id())
                ON CONFLICT(user_id) DO UPDATE SET enabled=true,role=EXCLUDED.role,
                    assigned_by=EXCLUDED.assigned_by,updated_at=now(){reset};
            END IF;
            RETURN 'ok';
        END
        $fn$
    """)


def upgrade() -> None:
    p = _schema()
    op.add_column(
        "enterprise_knowledge_memberships",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_enterprise_member_deleted_disabled",
        "enterprise_knowledge_memberships",
        "deleted_at IS NULL OR NOT enabled",
    )
    _assign_function(p, deletion=True)
    op.execute(f"""
        CREATE FUNCTION {p}knowledge_delete_enterprise_member(target uuid) RETURNS jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $fn$
        DECLARE
            subject {p}enterprise_knowledge_memberships%ROWTYPE;
            blockers jsonb;
            removed_spaces bigint;
            removed_folders bigint;
            removed_groups bigint;
            removed_creators bigint;
            closed_requests bigint;
        BEGIN
            PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
            LOCK TABLE {p}enterprise_knowledge_memberships IN SHARE ROW EXCLUSIVE MODE;
            IF {p}qwenpaw_enterprise_knowledge_role() IS DISTINCT FROM 'manager' THEN
                RETURN jsonb_build_object('code','forbidden');
            END IF;
            SELECT * INTO subject FROM {p}enterprise_knowledge_memberships WHERE user_id=target FOR UPDATE;
            IF NOT FOUND OR subject.deleted_at IS NOT NULL THEN
                RETURN jsonb_build_object('code','member_record_not_found');
            END IF;
            IF subject.enabled THEN RETURN jsonb_build_object('code','member_not_removed'); END IF;
            SELECT jsonb_agg(s.name ORDER BY s.name,s.id) INTO blockers
            FROM {p}knowledge_orphaned_spaces() s
            JOIN {p}knowledge_spaces owned ON owned.id=s.id
            WHERE owned.owner_user_id=target OR EXISTS (
                SELECT 1 FROM {p}knowledge_space_members m
                WHERE m.space_id=s.id AND m.user_id=target AND m.role='manager'
            );
            IF blockers IS NOT NULL THEN
                RETURN jsonb_build_object('code','member_handover_required','space_names',blockers);
            END IF;
            DELETE FROM {p}knowledge_folder_members WHERE user_id=target;
            GET DIAGNOSTICS removed_folders = ROW_COUNT;
            DELETE FROM {p}knowledge_space_members WHERE user_id=target;
            GET DIAGNOSTICS removed_spaces = ROW_COUNT;
            DELETE FROM {p}knowledge_group_members WHERE user_id=target;
            GET DIAGNOSTICS removed_groups = ROW_COUNT;
            DELETE FROM {p}knowledge_space_creator_grants WHERE user_id=target;
            GET DIAGNOSTICS removed_creators = ROW_COUNT;
            UPDATE {p}knowledge_space_access_requests
            SET status='rejected',decided_at=now(),decided_by={p}qwenpaw_current_user_id()
            WHERE requester_user_id=target AND status='pending';
            GET DIAGNOSTICS closed_requests = ROW_COUNT;
            UPDATE {p}enterprise_knowledge_memberships
            SET deleted_at=now(),updated_at=now(),assigned_by={p}qwenpaw_current_user_id() WHERE user_id=target;
            INSERT INTO {p}knowledge_space_audit_events(actor_id,action,target_id,details)
            VALUES({p}qwenpaw_current_user_id(),'enterprise_member_delete',target,
                jsonb_build_object('display_name',{p}knowledge_member_label(target),'role',subject.role,
                    'space_grants',removed_spaces,'folder_grants',removed_folders,
                    'group_memberships',removed_groups,'creator_grants',removed_creators,
                    'closed_access_requests',closed_requests));
            RETURN jsonb_build_object('code','ok');
        END
        $fn$
    """)
    op.execute(
        f"REVOKE ALL ON FUNCTION {p}knowledge_delete_enterprise_member(uuid) FROM PUBLIC"
    )
    has_runtime = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')"
            )
        )
        .scalar_one()
    )
    if has_runtime:
        op.execute(
            f"GRANT EXECUTE ON FUNCTION {p}knowledge_delete_enterprise_member(uuid) TO qwenpaw_runtime"
        )


def downgrade() -> None:
    p = _schema()
    if (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT EXISTS(SELECT 1 FROM {p}enterprise_knowledge_memberships WHERE deleted_at IS NOT NULL)"
            )
        )
        .scalar_one()
    ):
        raise RuntimeError("deleted_enterprise_members_prevent_downgrade")
    op.execute(f"DROP FUNCTION {p}knowledge_delete_enterprise_member(uuid)")
    _assign_function(p, deletion=False)
    op.drop_constraint(
        "ck_enterprise_member_deleted_disabled", "enterprise_knowledge_memberships"
    )
    op.drop_column("enterprise_knowledge_memberships", "deleted_at")
