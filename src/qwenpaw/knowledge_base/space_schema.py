"""Alembic helpers for enterprise knowledge ACLs and legacy compatibility."""

from __future__ import annotations

_DOCS = "enterprise_knowledge_documents"
_VERSIONS = "enterprise_knowledge_versions"
_PUBLICATIONS = "knowledge_enterprise_version_publications"
_ACL_TABLES = (
    "knowledge_organizations",
    "knowledge_spaces",
    "knowledge_folders",
    "knowledge_space_members",
    "knowledge_space_group_grants",
    "knowledge_folder_members",
    "knowledge_folder_group_grants",
    "knowledge_groups",
    "knowledge_group_members",
    "knowledge_space_creator_grants",
    "knowledge_space_access_requests",
    "knowledge_space_audit_events",
    _PUBLICATIONS,
)
_LEGACY_TABLES = (
    _DOCS,
    _VERSIONS,
    "enterprise_knowledge_memberships",
    "users",
    "conversations",
    "conversation_members",
    "knowledge_conversation_dependencies",
    "knowledge_personal_shares",
    "user_library_documents",
    "knowledge_versions",
    "knowledge_legacy_library_mappings",
)
_FUNCTIONS: tuple[str, ...] = (
    "_knowledge_role_rank(text)",
    "_knowledge_org_role(uuid)",
    "_knowledge_actor_space_rank(uuid,uuid)",
    "_knowledge_ancestors(uuid,uuid)",
    "_knowledge_actor_folder_rank(uuid,uuid,uuid)",
    "_knowledge_actor_can_access_space(uuid,uuid,uuid,text)",
    "knowledge_space_role(uuid,uuid)",
    "knowledge_actor_can_access_space(uuid,uuid,uuid,text)",
    "knowledge_actor_can_access_version(uuid,uuid,text)",
    "knowledge_can_access_version(uuid,text)",
    "knowledge_active_member(uuid)",
    "knowledge_active_member_ids()",
    "knowledge_member_label(uuid)",
    "knowledge_can_open_organization()",
    "knowledge_can_create_space()",
    "knowledge_can_request_space(uuid)",
    "knowledge_discover_spaces()",
    "_knowledge_group_used(uuid)",
    "knowledge_group_can_grant(uuid,uuid)",
    "knowledge_acl_lock()",
    "knowledge_claim_empty_compat_library()",
    "knowledge_orphaned_spaces()",
    "knowledge_recover_space_manager(uuid,uuid,text)",
    "knowledge_enterprise_conversation_version_audience(uuid,uuid)",
    "knowledge_shared_source_metadata(uuid,uuid,uuid)",
    "knowledge_share_recipient_metadata(uuid,uuid)",
    "knowledge_owns_source_conversation(uuid)",
    "_knowledge_lock_folder_tree()",
    "_knowledge_check_group_grant()",
    "_knowledge_check_group_member()",
    "_knowledge_check_space_policy()",
    "_knowledge_keep_scope_manager()",
    "_knowledge_preserve_document_access()",
    "_knowledge_record_publication()",
    "_knowledge_change_stamp()",
    "_knowledge_add_space_owner()",
)
_EXPOSED = {
    "knowledge_space_role(uuid,uuid)",
    "knowledge_actor_can_access_space(uuid,uuid,uuid,text)",
    "knowledge_can_access_version(uuid,text)",
    "knowledge_active_member(uuid)",
    "knowledge_active_member_ids()",
    "knowledge_member_label(uuid)",
    "knowledge_can_open_organization()",
    "knowledge_can_create_space()",
    "knowledge_can_request_space(uuid)",
    "knowledge_discover_spaces()",
    "knowledge_group_can_grant(uuid,uuid)",
    "knowledge_acl_lock()",
    "knowledge_claim_empty_compat_library()",
    "knowledge_orphaned_spaces()",
    "knowledge_recover_space_manager(uuid,uuid,text)",
    "knowledge_enterprise_conversation_version_audience(uuid,uuid)",
    "knowledge_shared_source_metadata(uuid,uuid,uuid)",
    "knowledge_share_recipient_metadata(uuid,uuid)",
    "knowledge_owns_source_conversation(uuid)",
}


def _security(
    op,
    prefix,
    runtime,
    signature,
    returns,
    body,
    *,
    language="sql",
    vol="STABLE",
    replace=False,
):
    p = "CREATE OR REPLACE FUNCTION" if replace else "CREATE FUNCTION"
    op.execute(
        f"{p} {prefix}{signature} RETURNS {returns} "
        f"LANGUAGE {language} {vol} SECURITY DEFINER SET search_path=pg_catalog AS $kb$ {body} $kb$"
    )


def _hierarchy(op, p, runtime):
    def define(sig, returns, body, **kwargs):
        _security(op, p, runtime, sig, returns, body, **kwargs)

    define(
        "_knowledge_role_rank(role_name text)",
        "integer",
        """
        SELECT CASE role_name WHEN 'viewer' THEN 1 WHEN 'contributor' THEN 2
               WHEN 'editor' THEN 3 WHEN 'manager' THEN 4 ELSE 0 END
    """,
        vol="IMMUTABLE",
    )
    define(
        "_knowledge_org_role(subject_id uuid)",
        "text",
        f"""
        SELECT m.role FROM {p}enterprise_knowledge_memberships m
        JOIN {p}users u ON u.id=m.user_id AND u.status='active'
        WHERE m.user_id=subject_id AND m.enabled
    """,
    )
    define(
        "_knowledge_actor_space_rank(subject_id uuid, target_space uuid)",
        "integer",
        f"""
        SELECT COALESCE((SELECT greatest(
          CASE WHEN s.visibility='organization' THEN {p}_knowledge_role_rank(s.default_role) ELSE 0 END,
          COALESCE((SELECT max({p}_knowledge_role_rank(m.role)) FROM {p}knowledge_space_members m
                    WHERE m.space_id=s.id AND m.user_id=subject_id),0),
          COALESCE((SELECT max({p}_knowledge_role_rank(g.role)) FROM {p}knowledge_space_group_grants g
                    JOIN {p}knowledge_group_members m ON m.group_id=g.group_id AND m.user_id=subject_id
                    WHERE g.space_id=s.id),0))
        FROM {p}knowledge_spaces s WHERE s.id=target_space AND s.archived_at IS NULL
        AND {p}_knowledge_org_role(subject_id) IS NOT NULL),0)
    """,
    )
    define(
        "_knowledge_ancestors(target_space uuid,target_folder uuid)",
        f"SETOF {p}knowledge_folders",
        f"""
        WITH RECURSIVE parents AS (
            SELECT id, parent_id, ARRAY[id] AS seen FROM {p}knowledge_folders
            WHERE id=target_folder AND space_id=target_space
            UNION ALL SELECT f.id,f.parent_id,parents.seen || f.id
            FROM parents JOIN {p}knowledge_folders f ON f.id=parents.parent_id AND f.space_id=target_space
            WHERE NOT f.id=ANY(parents.seen)
        ) SELECT f.* FROM parents JOIN {p}knowledge_folders f ON f.id=parents.id
    """,
    )
    define(
        "_knowledge_actor_folder_rank(subject_id uuid,target_space uuid,target_folder uuid)",
        "integer",
        f"""
        SELECT CASE WHEN rank=0 OR target_folder IS NULL THEN rank
            WHEN NOT EXISTS (SELECT 1 FROM {p}_knowledge_ancestors(target_space,target_folder) f WHERE f.parent_id IS NULL) THEN 0
            WHEN rank=4 THEN rank ELSE least(rank, COALESCE((
                SELECT min(greatest(COALESCE((SELECT max({p}_knowledge_role_rank(m.role))
                    FROM {p}knowledge_folder_members m WHERE m.folder_id=f.id AND m.user_id=subject_id),0),
                    COALESCE((SELECT max({p}_knowledge_role_rank(g.role)) FROM {p}knowledge_folder_group_grants g
                    JOIN {p}knowledge_group_members gm ON gm.group_id=g.group_id AND gm.user_id=subject_id
                    WHERE g.folder_id=f.id),0)))
                FROM {p}_knowledge_ancestors(target_space,target_folder) f WHERE f.restricted
            ),rank)) END
        FROM (SELECT {p}_knowledge_actor_space_rank(subject_id,target_space) AS rank) t
    """,
    )
    define(
        "_knowledge_actor_can_access_space(subject_id uuid,target_space uuid,target_folder uuid,action text)",
        "boolean",
        f"""
        SELECT COALESCE((SELECT rank >= CASE
            WHEN action IN ('view','read','preview','reference','download','discover') THEN 1
            WHEN action IN ('contribute','submit','upload') THEN 2
            WHEN action='edit' THEN 3
            WHEN action IN ('manage','publish','export','reshare') THEN 4 ELSE 5 END
            AND CASE action
                WHEN 'reference' THEN s.allow_reference AND NOT EXISTS (SELECT 1 FROM {p}_knowledge_ancestors(target_space,target_folder) WHERE NOT allow_reference)
                WHEN 'download' THEN s.allow_download AND NOT EXISTS (SELECT 1 FROM {p}_knowledge_ancestors(target_space,target_folder) WHERE NOT allow_download)
                WHEN 'export' THEN s.allow_export AND s.allow_download AND NOT EXISTS (SELECT 1 FROM {p}_knowledge_ancestors(target_space,target_folder) WHERE NOT allow_export OR NOT allow_download)
                WHEN 'reshare' THEN s.allow_reshare AND NOT EXISTS (SELECT 1 FROM {p}_knowledge_ancestors(target_space,target_folder) WHERE NOT allow_reshare)
                ELSE true END
        FROM {p}knowledge_spaces s, (SELECT {p}_knowledge_actor_folder_rank(subject_id,target_space,target_folder) AS rank) t
        WHERE s.id=target_space),false)
    """,
    )
    actor = f"{p}qwenpaw_current_user_id()"
    define(
        "knowledge_space_role(target_space uuid,target_folder uuid)",
        "text",
        f"""
        SELECT (ARRAY['viewer','contributor','editor','manager'])[{p}_knowledge_actor_folder_rank({actor},target_space,target_folder)]
    """,
    )
    define(
        "knowledge_actor_can_access_space(subject_id uuid,target_space uuid,target_folder uuid,action text)",
        "boolean",
        f"""
        SELECT COALESCE((subject_id={actor} OR {p}_knowledge_actor_space_rank({actor},target_space)=4)
            AND {p}_knowledge_actor_can_access_space(subject_id,target_space,target_folder,action),false)
    """,
    )
    define(
        "knowledge_actor_can_access_version(subject_id uuid,target_version uuid,action text)",
        "boolean",
        f"""
        SELECT EXISTS (SELECT 1 FROM {p}{_VERSIONS} v JOIN {p}{_DOCS} d ON d.id=v.document_id
          LEFT JOIN {p}{_PUBLICATIONS} r ON r.version_id=v.id AND r.document_id=d.id
          WHERE v.id=target_version AND {p}_knowledge_actor_can_access_space(subject_id,d.space_id,d.folder_id,action)
          AND (d.status='published' AND r.version_id IS NOT NULL AND r.revoked_at IS NULL
               OR (action NOT IN ('reference','reshare','export') AND (
                   {p}_knowledge_actor_folder_rank(subject_id,d.space_id,d.folder_id)=4
                   OR ((d.status='draft' AND v.id=d.current_version_id
                        OR d.status<>'withdrawn' AND v.id=d.pending_version_id) AND
                       ({p}_knowledge_actor_folder_rank(subject_id,d.space_id,d.folder_id)>=3
                        OR d.submitter_user_id=subject_id AND (d.status='draft' OR v.created_by=subject_id)))))))
    """,
    )
    define(
        "knowledge_can_access_version(target_version uuid,action text)",
        "boolean",
        f"""
        SELECT {p}knowledge_actor_can_access_version({actor},target_version,action)
    """,
    )


def _membership_functions(op, p, runtime, compat_space):
    def define(sig, returns, body, **kwargs):
        _security(op, p, runtime, sig, returns, body, **kwargs)

    actor = f"{p}qwenpaw_current_user_id()"
    define(
        "knowledge_active_member(subject_id uuid)",
        "boolean",
        f"""
        SELECT {p}_knowledge_org_role({actor}) IS NOT NULL AND {p}_knowledge_org_role(subject_id) IS NOT NULL
    """,
    )
    define(
        "knowledge_active_member_ids()",
        "SETOF uuid",
        f"""
        SELECT m.user_id FROM {p}enterprise_knowledge_memberships m
        JOIN {p}users u ON u.id=m.user_id AND u.status='active'
        WHERE m.enabled AND {p}_knowledge_org_role({actor}) IS NOT NULL
    """,
    )
    define(
        "knowledge_member_label(subject_id uuid)",
        "text",
        f"""
        SELECT COALESCE(NULLIF(u.display_name,''),u.username) FROM {p}users u
        JOIN {p}enterprise_knowledge_memberships m ON m.user_id=u.id
        WHERE u.id=subject_id AND {p}_knowledge_org_role({actor}) IS NOT NULL
    """,
    )
    define(
        "knowledge_can_open_organization()",
        "boolean",
        f"""
        SELECT COALESCE({p}_knowledge_org_role({actor})='manager',false)
    """,
    )
    define(
        "knowledge_can_create_space()",
        "boolean",
        f"""
        SELECT {p}_knowledge_org_role({actor}) IS NOT NULL AND EXISTS (
            SELECT 1 FROM {p}knowledge_organizations o WHERE o.creation_mode='all_members'
            OR {p}knowledge_can_open_organization() OR EXISTS (
                SELECT 1 FROM {p}knowledge_space_creator_grants g
                LEFT JOIN {p}knowledge_group_members m ON m.group_id=g.group_id AND m.user_id={actor}
                WHERE g.organization_id=o.id AND (g.user_id={actor} OR m.user_id IS NOT NULL)
            )
        )
    """,
    )
    define(
        "knowledge_can_request_space(target_space uuid)",
        "boolean",
        f"""
        SELECT EXISTS (SELECT 1 FROM {p}knowledge_spaces s WHERE s.id=target_space
            AND s.allow_access_request AND s.archived_at IS NULL
            AND {p}_knowledge_org_role({actor}) IS NOT NULL)
    """,
    )
    define(
        "knowledge_discover_spaces()",
        "TABLE(id uuid,name text,description text)",
        f"""
        SELECT s.id,s.name,s.description FROM {p}knowledge_spaces s
        WHERE s.allow_access_request AND s.archived_at IS NULL AND {p}_knowledge_org_role({actor}) IS NOT NULL
    """,
    )
    define(
        "_knowledge_group_used(target_group uuid)",
        "boolean",
        f"""
        SELECT EXISTS (SELECT 1 FROM {p}knowledge_space_group_grants WHERE group_id=target_group)
            OR EXISTS (SELECT 1 FROM {p}knowledge_folder_group_grants WHERE group_id=target_group)
    """,
    )
    define(
        "knowledge_group_can_grant(target_group uuid,target_user uuid)",
        "boolean",
        f"""
        SELECT {p}knowledge_can_open_organization() AND {p}_knowledge_org_role(target_user) IS NOT NULL
            AND (target_user <> {actor} OR NOT {p}_knowledge_group_used(target_group))
            AND NOT EXISTS (
                SELECT 1 FROM (
                    SELECT space_id FROM {p}knowledge_space_group_grants WHERE group_id=target_group
                    UNION SELECT space_id FROM {p}knowledge_folder_group_grants WHERE group_id=target_group
                ) consumers WHERE {p}_knowledge_actor_space_rank({actor},consumers.space_id)<>4
            )
    """,
    )
    define(
        "knowledge_acl_lock()",
        "bigint",
        f"""
        SELECT access_revision FROM {p}knowledge_organizations
        WHERE {p}_knowledge_org_role({actor}) IS NOT NULL FOR UPDATE
    """,
        vol="VOLATILE",
    )
    define(
        "knowledge_claim_empty_compat_library()",
        "boolean",
        f"""
        BEGIN
            IF NOT {p}knowledge_can_open_organization() THEN RETURN false; END IF;
            PERFORM {p}knowledge_acl_lock();
            UPDATE {p}knowledge_spaces SET owner_user_id={actor}
            WHERE id='{compat_space}' AND owner_user_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM {p}{_DOCS} WHERE space_id='{compat_space}')
              AND NOT EXISTS (SELECT 1 FROM {p}knowledge_space_members WHERE space_id='{compat_space}');
            IF NOT FOUND THEN RETURN false; END IF;
            INSERT INTO {p}knowledge_space_members(space_id,user_id,role) VALUES ('{compat_space}',{actor},'manager');
            RETURN true;
        END
    """,
        language="plpgsql",
        vol="VOLATILE",
    )
    define(
        "knowledge_orphaned_spaces()",
        "TABLE(id uuid,name text)",
        f"""
        SELECT s.id,s.name FROM {p}knowledge_spaces s
        WHERE {p}knowledge_can_open_organization() AND s.archived_at IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM {p}knowledge_space_members m
              WHERE m.space_id=s.id AND m.role='manager' AND {p}_knowledge_org_role(m.user_id) IS NOT NULL
          )
          AND (
              s.id<>'{compat_space}' OR s.owner_user_id IS NOT NULL
              OR EXISTS (SELECT 1 FROM {p}{_DOCS} d WHERE d.space_id=s.id)
              OR EXISTS (SELECT 1 FROM {p}knowledge_space_members m WHERE m.space_id=s.id)
          )
        """,
    )
    define(
        "knowledge_recover_space_manager(target_space uuid,successor_id uuid,reason text)",
        "text",
        f"""
        BEGIN
            IF NOT {p}knowledge_can_open_organization() OR successor_id={actor} THEN
                RETURN 'forbidden';
            END IF;
            IF COALESCE(char_length(btrim(reason)),0) NOT BETWEEN 1 AND 1024 THEN
                RETURN 'invalid_reason';
            END IF;
            PERFORM {p}knowledge_acl_lock();
            IF NOT {p}knowledge_can_open_organization() THEN RETURN 'forbidden'; END IF;
            IF NOT EXISTS (
                SELECT 1 FROM {p}knowledge_spaces s WHERE s.id=target_space AND s.archived_at IS NULL
            ) THEN RETURN 'space_not_found'; END IF;
            IF NOT EXISTS (
                SELECT 1 FROM {p}knowledge_orphaned_spaces() s WHERE s.id=target_space
            ) THEN RETURN 'space_not_orphaned'; END IF;
            IF {p}_knowledge_org_role(successor_id) IS NULL THEN RETURN 'principal_not_found'; END IF;

            INSERT INTO {p}knowledge_space_members(space_id,user_id,role) VALUES (target_space,successor_id,'manager')
            ON CONFLICT (space_id,user_id) DO UPDATE SET role=EXCLUDED.role;
            UPDATE {p}knowledge_spaces SET owner_user_id=successor_id,updated_at=now() WHERE id=target_space;
            INSERT INTO {p}knowledge_space_audit_events(space_id,actor_id,action,target_id,details)
            VALUES (target_space,{actor},'space_manager_recovered',successor_id,jsonb_build_object('reason',btrim(reason)));
            RETURN 'ok';
        END
        """,
        language="plpgsql",
        vol="VOLATILE",
    )


def _references(op, p, runtime, *, legacy=False):
    actor = f"{p}qwenpaw_current_user_id()"
    if legacy:
        _security(
            op,
            p,
            runtime,
            "knowledge_enterprise_can_read_version(versionid uuid)",
            "boolean",
            f"""
            SELECT {p}qwenpaw_enterprise_knowledge_role() IS NOT NULL AND EXISTS (
                SELECT 1 FROM {p}{_DOCS} WHERE status='published' AND current_version_id=versionid)
        """,
            replace=True,
        )
        _security(
            op,
            p,
            runtime,
            "knowledge_enterprise_conversation_audience(target_chat_id uuid,candidate_id uuid)",
            "boolean",
            f"""
            SELECT EXISTS (SELECT 1 FROM {p}conversations c WHERE c.id=target_chat_id
                AND c.owner_user_id={actor} AND c.status<>'deleted') AND NOT EXISTS (
                SELECT 1 FROM (SELECT user_id FROM {p}conversation_members WHERE conversation_id=target_chat_id AND role='viewer'
                               UNION SELECT candidate_id WHERE candidate_id IS NOT NULL) audience
                WHERE NOT EXISTS (SELECT 1 FROM {p}enterprise_knowledge_memberships m JOIN {p}users u ON u.id=m.user_id
                                  WHERE m.user_id=audience.user_id AND m.enabled AND u.status='active'))
        """,
            replace=True,
        )
        return
    _security(
        op,
        p,
        runtime,
        "knowledge_enterprise_can_read_version(versionid uuid)",
        "boolean",
        f"""
        SELECT {p}knowledge_actor_can_access_version({actor},versionid,'reference')
    """,
        replace=True,
    )
    _security(
        op,
        p,
        runtime,
        "knowledge_enterprise_conversation_audience(target_chat_id uuid,candidate_id uuid)",
        "boolean",
        f"""
        WITH audience AS (
            SELECT {actor} AS user_id
            UNION SELECT cm.user_id FROM {p}conversation_members cm WHERE cm.conversation_id=target_chat_id AND cm.role='viewer'
            UNION SELECT candidate_id WHERE candidate_id IS NOT NULL
        )
        SELECT EXISTS (SELECT 1 FROM {p}conversations c WHERE c.id=target_chat_id
            AND c.owner_user_id={actor} AND c.status<>'deleted')
            AND NOT EXISTS (SELECT 1 FROM audience WHERE {p}_knowledge_org_role(user_id) IS NULL)
            AND NOT EXISTS (
                SELECT 1 FROM {p}knowledge_conversation_dependencies d CROSS JOIN audience
                WHERE d.conversation_id=target_chat_id AND d.owner_user_id={actor} AND d.source='enterprise'
                  AND NOT {p}knowledge_actor_can_access_version(audience.user_id,d.version_id,'reference'))
    """,
        replace=True,
    )
    _security(
        op,
        p,
        runtime,
        "knowledge_enterprise_conversation_version_audience(target_chat uuid,target_version uuid)",
        "boolean",
        f"""
        SELECT EXISTS (SELECT 1 FROM {p}conversations c WHERE c.id=target_chat
            AND c.owner_user_id={actor} AND c.status<>'deleted')
            AND {p}knowledge_actor_can_access_version({actor},target_version,'reference') AND NOT EXISTS (
                SELECT 1 FROM {p}conversation_members m WHERE m.conversation_id=target_chat AND m.role='viewer'
                AND NOT {p}knowledge_actor_can_access_version(m.user_id,target_version,'reference'))
    """,
    )
    _security(
        op,
        p,
        runtime,
        "knowledge_shared_source_metadata(target_owner uuid,target_document uuid,target_version uuid)",
        "jsonb",
        f"""
        SELECT jsonb_build_object('shared_by',coalesce(NULLIF(u.display_name,''),u.username),'source_kind',d.source_kind)
        FROM {p}knowledge_personal_shares s JOIN {p}users u ON u.id=s.owner_user_id
        JOIN {p}user_library_documents d ON d.id=s.document_id AND d.owner_user_id=s.owner_user_id
        JOIN {p}knowledge_versions v ON v.id=s.version_id AND v.owner_user_id=s.owner_user_id AND v.document_id=s.document_id
        WHERE s.owner_user_id=target_owner AND s.document_id=target_document AND s.version_id=target_version
            AND s.recipient_user_id={actor} AND s.revoked_at IS NULL
            AND {p}knowledge_can_read_version(target_owner,target_version)
    """,
    )
    _security(
        op,
        p,
        runtime,
        "knowledge_share_recipient_metadata(target_document uuid,target_recipient uuid)",
        "jsonb",
        f"""
        SELECT jsonb_build_object('username',u.username,'display_name',u.display_name)
        FROM {p}knowledge_personal_shares s JOIN {p}users u ON u.id=s.recipient_user_id WHERE s.owner_user_id={actor}
            AND s.document_id=target_document AND s.recipient_user_id=target_recipient
    """,
    )
    _security(
        op,
        p,
        runtime,
        "knowledge_owns_source_conversation(target_chat uuid)",
        "boolean",
        f"""
        SELECT EXISTS (
            SELECT 1 FROM {p}conversations c WHERE c.id=target_chat AND c.owner_user_id={actor}
              AND c.status<>'deleted'
        )
        """,
    )


_STAMP_TABLES = tuple(
    table
    for table in _ACL_TABLES
    if table not in {"knowledge_organizations", "knowledge_space_audit_events"}
) + (_DOCS, _VERSIONS, "enterprise_knowledge_memberships", "users")
_TRIGGERS = (
    (
        (
            "knowledge_folders",
            "knowledge_lock_folder_tree",
            "BEFORE INSERT OR UPDATE OF parent_id,space_id",
            "_knowledge_lock_folder_tree",
        ),
        (
            "knowledge_space_group_grants",
            "knowledge_check_group_grant",
            "BEFORE INSERT OR UPDATE",
            "_knowledge_check_group_grant",
        ),
        (
            "knowledge_folder_group_grants",
            "knowledge_check_group_grant",
            "BEFORE INSERT OR UPDATE",
            "_knowledge_check_group_grant",
        ),
        (
            "knowledge_group_members",
            "knowledge_check_group_member",
            "BEFORE INSERT OR UPDATE",
            "_knowledge_check_group_member",
        ),
        (
            "knowledge_spaces",
            "knowledge_check_space_policy",
            "BEFORE INSERT OR UPDATE",
            "_knowledge_check_space_policy",
        ),
        (
            "knowledge_space_members",
            "knowledge_keep_scope_manager",
            "BEFORE UPDATE OF role OR DELETE",
            "_knowledge_keep_scope_manager",
        ),
        (
            _DOCS,
            "knowledge_preserve_document_access",
            "BEFORE UPDATE",
            "_knowledge_preserve_document_access",
        ),
        (
            _DOCS,
            "knowledge_record_publication",
            "AFTER INSERT OR UPDATE OF status,current_version_id",
            "_knowledge_record_publication",
        ),
        (
            "knowledge_spaces",
            "knowledge_add_space_owner",
            "AFTER INSERT",
            "_knowledge_add_space_owner",
        ),
        (
            "knowledge_organizations",
            "knowledge_change_organization_policy",
            "AFTER UPDATE OF name,creation_mode",
            "_knowledge_change_stamp",
        ),
    )
    + tuple(
        (
            table,
            "knowledge_change_stamp",
            "AFTER INSERT OR UPDATE OR DELETE",
            "_knowledge_change_stamp",
        )
        for table in _STAMP_TABLES
        if table != "users"
    )
    + (
        (
            "users",
            "knowledge_change_stamp",
            "AFTER UPDATE OF status",
            "_knowledge_change_stamp",
        ),
    )
)


def _triggers(op, p, runtime):
    actor = f"{p}qwenpaw_current_user_id()"

    def define(signature, body):
        _security(
            op,
            p,
            runtime,
            signature,
            "trigger",
            body,
            language="plpgsql",
            vol="VOLATILE",
        )

    define(
        "_knowledge_lock_folder_tree()",
        f"""
        BEGIN
            PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
            IF NEW.parent_id IS NOT NULL AND (NEW.parent_id=NEW.id OR EXISTS (
                SELECT 1 FROM {p}_knowledge_ancestors(NEW.space_id,NEW.parent_id) f WHERE f.id=NEW.id
            )) THEN RAISE EXCEPTION 'knowledge_folder_cycle' USING ERRCODE='23514'; END IF;
            RETURN NEW;
        END
    """,
    )
    define(
        "_knowledge_check_group_grant()",
        f"""
        BEGIN
            PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
            IF {actor} IS NOT NULL AND {p}_knowledge_actor_space_rank({actor},NEW.space_id)<>4 THEN
                RAISE EXCEPTION 'knowledge_group_scope_forbidden' USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END
    """,
    )
    define(
        "_knowledge_check_group_member()",
        f"""
        BEGIN
            PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
            IF {actor} IS NOT NULL AND NOT {p}knowledge_group_can_grant(NEW.group_id,NEW.user_id) THEN
                RAISE EXCEPTION 'knowledge_group_membership_forbidden' USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END
    """,
    )
    define(
        "_knowledge_check_space_policy()",
        f"""
        BEGIN
            PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
            IF {actor} IS NOT NULL AND NEW.visibility='organization'
               AND (TG_OP='INSERT' OR NEW.visibility<>OLD.visibility
                    OR {p}_knowledge_role_rank(NEW.default_role)>{p}_knowledge_role_rank(OLD.default_role))
               AND NOT {p}knowledge_can_open_organization() THEN
                RAISE EXCEPTION 'knowledge_organization_visibility_forbidden' USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END
    """,
    )
    define(
        "_knowledge_keep_scope_manager()",
        f"""
        BEGIN
            IF OLD.role='manager' AND (TG_OP='DELETE' OR NEW.role<>'manager')
               AND {actor} IS NOT NULL AND {p}_knowledge_org_role(OLD.user_id) IS NOT NULL THEN
                PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
                IF NOT EXISTS (
                    SELECT 1 FROM {p}knowledge_space_members m
                    WHERE m.space_id=OLD.space_id AND m.user_id<>OLD.user_id AND m.role='manager'
                      AND {p}_knowledge_org_role(m.user_id) IS NOT NULL
                ) THEN RAISE EXCEPTION 'knowledge_last_space_manager' USING ERRCODE='23514'; END IF;
            END IF;
            IF TG_OP='DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END
    """,
    )
    define(
        "_knowledge_preserve_document_access()",
        f"""
        BEGIN
            PERFORM 1 FROM {p}knowledge_organizations FOR UPDATE;
            IF {actor} IS NULL THEN RETURN NEW; END IF;
            IF NEW.submitter_user_id IS DISTINCT FROM OLD.submitter_user_id AND (
                NEW.submitter_user_id IS NOT NULL OR EXISTS (
                    SELECT 1 FROM {p}users u WHERE u.id=OLD.submitter_user_id
                )
            ) THEN
                RAISE EXCEPTION 'knowledge_submitter_immutable' USING ERRCODE='42501';
            END IF;
            IF (NEW.id,NEW.created_at,NEW.source_kind,NEW.source_type,NEW.source_agent_key,NEW.source_conversation_id)
              IS DISTINCT FROM
               (OLD.id,OLD.created_at,OLD.source_kind,OLD.source_type,OLD.source_agent_key,OLD.source_conversation_id)
            THEN RAISE EXCEPTION 'knowledge_origin_immutable' USING ERRCODE='42501'; END IF;
            IF (NEW.space_id,NEW.folder_id) IS DISTINCT FROM (OLD.space_id,OLD.folder_id)
               AND NOT ({p}_knowledge_actor_can_access_space({actor},OLD.space_id,OLD.folder_id,'manage')
                   AND {p}_knowledge_actor_can_access_space({actor},NEW.space_id,NEW.folder_id,'manage')) THEN
                RAISE EXCEPTION 'knowledge_move_forbidden' USING ERRCODE='42501';
            END IF;
            IF (NEW.status,NEW.current_version_id) IS DISTINCT FROM (OLD.status,OLD.current_version_id)
               AND NOT {p}_knowledge_actor_can_access_space({actor},NEW.space_id,NEW.folder_id,'publish') THEN
                RAISE EXCEPTION 'knowledge_publish_forbidden' USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END
    """,
    )
    define(
        "_knowledge_record_publication()",
        f"""
        BEGIN
            IF NEW.status='published' AND NEW.current_version_id IS NOT NULL
                AND (TG_OP='INSERT' OR NEW.current_version_id IS DISTINCT FROM OLD.current_version_id OR OLD.status<>'published') THEN
                INSERT INTO {p}{_PUBLICATIONS}(version_id,document_id,published_by,evidence)
                VALUES (NEW.current_version_id,NEW.id,{actor},'explicit')
                ON CONFLICT (version_id) DO NOTHING;
                IF {actor} IS NOT NULL THEN
                    INSERT INTO {p}knowledge_space_audit_events(space_id,actor_id,action,target_id,details)
                    VALUES (NEW.space_id,{actor},'version_publish',NEW.current_version_id,jsonb_build_object('document_id',NEW.id));
                END IF;
            ELSIF TG_OP='UPDATE' AND NEW.status='withdrawn' AND OLD.status<>'withdrawn' AND {actor} IS NOT NULL THEN
                INSERT INTO {p}knowledge_space_audit_events(space_id,actor_id,action,target_id)
                VALUES (NEW.space_id,{actor},'document_withdraw',NEW.id);
            END IF;
            RETURN NULL;
        END
    """,
    )
    define(
        "_knowledge_change_stamp()",
        f"""
        BEGIN
            IF TG_OP='UPDATE' AND NEW IS NOT DISTINCT FROM OLD THEN RETURN NULL; END IF;
            IF TG_TABLE_NAME='users' THEN
                IF NOT EXISTS (SELECT 1 FROM {p}enterprise_knowledge_memberships WHERE user_id=NEW.id) THEN
                    RETURN NULL;
                END IF;
            END IF;
            IF TG_TABLE_NAME='knowledge_space_access_requests' AND TG_OP='INSERT' THEN
                INSERT INTO {p}knowledge_space_audit_events(space_id,actor_id,action,target_id)
                VALUES (NEW.space_id,NEW.requester_user_id,'access_request_submit',NEW.id);
            END IF;
            UPDATE {p}knowledge_organizations SET access_revision=access_revision+1;
            RETURN NULL;
        END
    """,
    )
    define(
        "_knowledge_add_space_owner()",
        f"""
        BEGIN
            IF NEW.owner_user_id IS NOT NULL THEN
                INSERT INTO {p}knowledge_space_members(space_id,user_id,role) VALUES (NEW.id,NEW.owner_user_id,'manager')
                ON CONFLICT (space_id,user_id) DO NOTHING;
            END IF;
            RETURN NULL;
        END
    """,
    )
    for table, name, event, function in _TRIGGERS:
        op.execute(
            f"CREATE TRIGGER {name} {event} ON {p}{table} FOR EACH ROW EXECUTE FUNCTION {p}{function}()"
        )


_LEGACY_POLICIES = {
    _DOCS: ("document_view", "document_submit", "document_govern"),
    _VERSIONS: ("version_view", "version_submit"),
}


def _policy(op, p, table, action, *, using=None, check=None, name=None):
    name = name or f"knowledge_space_{action.lower()}"
    statement = f"CREATE POLICY {name} ON {p}{table} FOR {action}"
    if using:
        statement += f" USING ({using})"
    if check:
        statement += f" WITH CHECK ({check})"
    op.execute(statement)


def _policies(op, p, runtime):
    actor = f"{p}qwenpaw_current_user_id()"
    active = f"{p}knowledge_active_member({actor})"
    governance = f"{p}knowledge_can_open_organization()"

    def access(space="space_id", folder="NULL", action="view"):
        return f"{p}knowledge_actor_can_access_space({actor},{space},{folder},'{action}')"

    def policy(table, action, **kwargs):
        _policy(op, p, table, action, **kwargs)

    def grant(table, access_list):
        if runtime:
            op.execute(
                f"GRANT {access_list} ON TABLE {p}{table} TO qwenpaw_runtime"
            )

    for table, policies in _LEGACY_POLICIES.items():
        for name in policies:
            op.execute(f"DROP POLICY {name} ON {p}{table}")

    policy("knowledge_organizations", "SELECT", using=active)
    policy(
        "knowledge_organizations", "UPDATE", using=governance, check=governance
    )
    grant(
        "knowledge_organizations",
        "SELECT, UPDATE (name,creation_mode,updated_at)",
    )
    policy("knowledge_spaces", "SELECT", using=access("id"))
    policy(
        "knowledge_spaces",
        "INSERT",
        check=f"owner_user_id={actor} AND {p}knowledge_can_create_space() "
        f"AND (visibility='restricted' OR {governance})",
    )
    manager = access("id", action="manage")
    policy("knowledge_spaces", "UPDATE", using=manager, check=manager)
    grant(
        "knowledge_spaces",
        "SELECT, INSERT, UPDATE (name,description,visibility,default_role,allow_reference,allow_download,allow_export,allow_reshare,allow_access_request,archived_at,updated_at)",
    )

    folder = "knowledge_folders"
    policy(folder, "SELECT", using=access(folder="id"))
    policy(folder, "INSERT", check=access(action="manage"))
    policy(
        folder,
        "UPDATE",
        using=access(folder="id", action="manage"),
        check=access(action="manage"),
    )
    policy(folder, "DELETE", using=access(folder="id", action="manage"))
    grant(
        folder,
        "SELECT, INSERT, DELETE, UPDATE (parent_id,name,restricted,allow_reference,allow_download,allow_export,allow_reshare,updated_at)",
    )

    for table in (
        "knowledge_space_members",
        "knowledge_space_group_grants",
        "knowledge_folder_members",
        "knowledge_folder_group_grants",
    ):
        scope = "folder_id" if table.startswith("knowledge_folder") else "NULL"
        manager = access(folder=scope, action="manage")
        direct = table.endswith("_members")
        readable = f"{manager} OR user_id={actor}" if direct else manager
        eligible = (
            f"{manager} AND {p}knowledge_active_member(user_id)"
            if direct
            else manager
        )
        policy(table, "SELECT", using=readable)
        policy(table, "INSERT", check=eligible)
        policy(table, "UPDATE", using=manager, check=eligible)
        policy(table, "DELETE", using=manager)
        grant(table, "SELECT, INSERT, UPDATE (role), DELETE")

    for table in (
        "knowledge_groups",
        "knowledge_group_members",
        "knowledge_space_creator_grants",
    ):
        policy(
            table,
            "SELECT",
            using=governance if table.endswith("_grants") else active,
        )
        insertable = (
            f"{p}knowledge_group_can_grant(group_id,user_id)"
            if table == "knowledge_group_members"
            else governance
        )
        if table == "knowledge_groups":
            insertable += f" AND created_by={actor}"
            policy(table, "UPDATE", using=governance, check=governance)
            grant(table, "SELECT, INSERT, UPDATE (name,updated_at)")
        else:
            policy(table, "DELETE", using=governance)
            grant(table, "SELECT, INSERT, DELETE")
        policy(table, "INSERT", check=insertable)

    table = "knowledge_space_access_requests"
    manager = access(action="manage")
    request = f"requester_user_id={actor} AND {p}knowledge_can_request_space(space_id)"
    policy(
        table,
        "SELECT",
        using=f"({active} AND requester_user_id={actor}) OR {manager}",
    )
    policy(
        table,
        "INSERT",
        check=f"{request} AND NOT {access()} AND status='pending' AND decided_at IS NULL AND decided_by IS NULL",
    )
    policy(
        table,
        "UPDATE",
        using=f"{manager} AND status='pending' AND requester_user_id<>{actor}",
        check=f"{manager} AND requester_user_id<>{actor} AND status IN ('approved','rejected') AND decided_at IS NOT NULL AND decided_by={actor}",
    )
    grant(table, "SELECT, INSERT, UPDATE (status,decided_at,decided_by)")
    table = "knowledge_space_audit_events"
    policy(
        table,
        "SELECT",
        using=f"(space_id IS NULL AND {governance}) OR {manager}",
    )
    policy(
        table,
        "INSERT",
        check=f"actor_id={actor} AND ((space_id IS NULL AND {governance}) "
        f"OR {access()})",
    )
    grant(table, "SELECT, INSERT")

    scope = access(folder="folder_id")
    editable = access(folder="folder_id", action="edit")
    contributable = access(folder="folder_id", action="contribute")
    manager = access(folder="folder_id", action="manage")
    writable = f"{editable} OR (status='draft' AND submitter_user_id={actor} AND {contributable})"
    policy(
        _DOCS,
        "SELECT",
        using=f"{scope} AND (status='published' OR {manager} "
        f"OR (status='draft' AND (submitter_user_id={actor} OR {editable})))",
        name="document_view",
    )
    policy(
        _DOCS,
        "INSERT",
        check=f"{contributable} AND status='draft' AND submitter_user_id={actor}",
        name="document_submit",
    )
    policy(
        _DOCS, "UPDATE", using=writable, check=writable, name="document_govern"
    )
    policy(
        _VERSIONS,
        "SELECT",
        using=f"{p}knowledge_can_access_version(id,'view')",
        name="version_view",
    )
    policy(
        _VERSIONS,
        "INSERT",
        check=f"(created_by IS NULL OR created_by={actor}) AND EXISTS ("
        f"SELECT 1 FROM {p}{_DOCS} WHERE id={_VERSIONS}.document_id AND ({writable}))",
        name="version_submit",
    )
    policy(
        _PUBLICATIONS,
        "SELECT",
        using=f"{p}knowledge_can_access_version(version_id,'view')",
    )
    can_publish = f"EXISTS (SELECT 1 FROM {p}{_DOCS} WHERE id={_PUBLICATIONS}.document_id AND {manager})"
    policy(
        _PUBLICATIONS,
        "UPDATE",
        using=f"revoked_at IS NULL AND {can_publish}",
        check=f"revoked_at IS NOT NULL AND revoked_by={actor} AND {can_publish}",
    )
    grant(_PUBLICATIONS, "SELECT, UPDATE (revoked_at,revoked_by)")


def install_access(op, schema, *, compat_space):
    p = f'"{schema}".'
    runtime = (
        op.get_bind()
        .exec_driver_sql(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')"
        )
        .scalar_one()
    )
    for table in _ACL_TABLES:
        op.execute(f"ALTER TABLE {p}{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {p}{table} FORCE ROW LEVEL SECURITY")
    for table in _ACL_TABLES:
        op.execute(
            f"CREATE POLICY knowledge_space_owner_internal ON {p}{table} TO CURRENT_USER USING (true) WITH CHECK (true)"
        )
    _hierarchy(op, p, runtime)
    _membership_functions(op, p, runtime, compat_space)
    _references(op, p, runtime)
    _triggers(op, p, runtime)
    _policies(op, p, runtime)
    for signature in _FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {p}{signature} FROM PUBLIC")
        if runtime and signature in _EXPOSED:
            op.execute(
                f"GRANT EXECUTE ON FUNCTION {p}{signature} TO qwenpaw_runtime"
            )


def install_legacy_owner_access(op, schema):
    # Migration owner needs the verified legacy rows even under FORCE RLS.
    p = f'"{schema}".'
    for table in _LEGACY_TABLES:
        op.execute(
            f"CREATE POLICY knowledge_space_owner_internal ON {p}{table} TO CURRENT_USER USING (true) WITH CHECK (true)"
        )


def restore_legacy_access(op, schema):
    p = f'"{schema}".'
    actor = f"{p}qwenpaw_current_user_id()"
    role = f"{p}qwenpaw_enterprise_knowledge_role()"
    for table, name, _, _ in _TRIGGERS:
        op.execute(f"DROP TRIGGER {name} ON {p}{table}")
    for table, policies in _LEGACY_POLICIES.items():
        for name in policies:
            op.execute(f"DROP POLICY {name} ON {p}{table}")
    for table in (*_ACL_TABLES, *_LEGACY_TABLES):
        for name in (
            "knowledge_space_owner_internal",
            "knowledge_space_select",
            "knowledge_space_insert",
            "knowledge_space_update",
            "knowledge_space_delete",
        ):
            op.execute(f"DROP POLICY IF EXISTS {name} ON {p}{table}")
    _references(op, p, False, legacy=True)
    for signature in reversed(_FUNCTIONS):
        op.execute(f"DROP FUNCTION {p}{signature}")
    _policy(
        op,
        p,
        _DOCS,
        "SELECT",
        using=f"{role} IS NOT NULL AND (status='published' OR "
        f"(status='draft' AND submitter_user_id={actor}) OR {role}='manager')",
        name="document_view",
    )
    _policy(
        op,
        p,
        _DOCS,
        "INSERT",
        check=f"{role} IS NOT NULL AND submitter_user_id={actor} AND status='draft'",
        name="document_submit",
    )
    _policy(
        op,
        p,
        _DOCS,
        "UPDATE",
        using=f"{role}='manager'",
        check=f"{role}='manager'",
        name="document_govern",
    )
    _policy(
        op,
        p,
        _VERSIONS,
        "SELECT",
        using=f"EXISTS(SELECT 1 FROM {p}{_DOCS} d WHERE d.id={_VERSIONS}.document_id "
        f"AND (d.current_version_id={_VERSIONS}.id OR {role}='manager'))",
        name="version_view",
    )
    _policy(
        op,
        p,
        _VERSIONS,
        "INSERT",
        check=f"EXISTS(SELECT 1 FROM {p}{_DOCS} d WHERE d.id={_VERSIONS}.document_id "
        f"AND d.status='draft' AND d.submitter_user_id={actor}) OR {role}='manager'",
        name="version_submit",
    )
