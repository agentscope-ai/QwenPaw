"""添加用户独立的个人知识目录，保留旧物理路径和版本。"""

import re

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0031_personal_knowledge_folders"
down_revision = "0030_knowledge_spaces"
branch_labels = None
depends_on = None

_FOLDERS = "personal_knowledge_folders"
_DOCUMENTS = "user_library_documents"
_NIL = "00000000-0000-0000-0000-000000000000"


def _schema() -> str:
    value = (
        op.get_bind().execute(sa.text("SELECT current_schema()")).scalar_one()
    )
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-z][a-z0-9_]{0,62}", value
    ):
        raise RuntimeError("invalid_database_schema")
    return f'"{value}"'


def _migrate_existing_paths(schema: str) -> None:
    # 旧路径仅用于分类，路径原值和版本所用时间戳留在原表。
    op.execute(f"""
        CREATE TEMP TABLE personal_knowledge_folder_backfill ON COMMIT DROP AS
        WITH path_parts AS (
            SELECT d.id AS document_id,d.owner_user_id,d.relative_path,
                   string_to_array(d.relative_path,'/') AS parts
            FROM {schema}.{_DOCUMENTS} d
            WHERE NOT EXISTS (
                SELECT 1 FROM {schema}.knowledge_legacy_library_mappings m
                WHERE m.owner_user_id=d.owner_user_id AND m.legacy_id=d.id AND m.status='deleted'
            )
        ), classified AS (
            SELECT document_id,owner_user_id,CASE
                WHEN cardinality(parts)>65 OR relative_path~'[[:cntrl:]]'
                  OR strpos(relative_path,chr(92))>0 OR strpos(relative_path,':')>0
                  OR EXISTS (
                      SELECT 1 FROM unnest(parts) AS part(segment)
                      WHERE segment IN ('','.','..') OR segment<>btrim(segment)
                  )
                  OR EXISTS (
                      SELECT 1 FROM unnest(parts[1:cardinality(parts)-1]) AS dir(segment)
                      WHERE char_length(segment)>128 OR left(segment,1) IN ('.','~')
                         OR lower(segment) IN (
                             'artifact','artifacts','attachment','attachments','temp','tmp',
                             'media','sessions','workspace','workspaces','user_workspaces','user_libraries'
                         )
                         OR segment~*'^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$'
                         OR segment~*'^[0-9a-f]{{32}}$'
                  ) THEN ARRAY['历史导入']
                ELSE parts[1:cardinality(parts)-1]
            END AS folders FROM path_parts
        )
        SELECT * FROM classified WHERE cardinality(folders)>0
    """)
    op.execute(f"""
        INSERT INTO {schema}.{_FOLDERS}(id,owner_user_id,parent_id,name)
        SELECT DISTINCT md5('personal-folder:'||owner_user_id::text||':'||folders[1:depth]::text)::uuid,
            owner_user_id, CASE WHEN depth>1 THEN
                md5('personal-folder:'||owner_user_id::text||':'||folders[1:depth-1]::text)::uuid
            END, folders[depth]
        FROM pg_temp.personal_knowledge_folder_backfill
        CROSS JOIN LATERAL generate_series(1,cardinality(folders)) AS levels(depth)
    """)
    op.execute(f"""
        UPDATE {schema}.{_DOCUMENTS} d
        SET folder_id=md5('personal-folder:'||b.owner_user_id::text||':'||b.folders::text)::uuid
        FROM pg_temp.personal_knowledge_folder_backfill b
        WHERE d.id=b.document_id AND d.owner_user_id=b.owner_user_id
    """)


def _protect_tree(schema: str) -> None:
    actor = f"{schema}.qwenpaw_current_user_id()"
    op.execute(f"ALTER TABLE {schema}.{_FOLDERS} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {schema}.{_FOLDERS} FORCE ROW LEVEL SECURITY")
    op.execute(f"""
        CREATE POLICY personal_folder_migration_owner ON {schema}.{_FOLDERS}
        TO CURRENT_USER USING (true) WITH CHECK (true)
    """)
    op.execute(f"""
        CREATE POLICY personal_folder_owner ON {schema}.{_FOLDERS}
        USING (owner_user_id={actor}) WITH CHECK (owner_user_id={actor})
    """)
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='qwenpaw_runtime')"
            )
        )
        .scalar_one()
    ):
        op.execute(f"""
            GRANT SELECT, INSERT, UPDATE (name,parent_id,updated_at)
            ON {schema}.{_FOLDERS} TO qwenpaw_runtime
        """)
    op.execute(f"""
        CREATE FUNCTION {schema}.personal_folder_preserve_tree() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $folder$
        BEGIN
            IF TG_OP='UPDATE' AND (NEW.owner_user_id,NEW.id) IS DISTINCT FROM (OLD.owner_user_id,OLD.id) THEN
                RAISE EXCEPTION 'personal_folder_identity_immutable' USING ERRCODE='23514';
            END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended('personal-folders:'||NEW.owner_user_id::text,0));
            IF NEW.parent_id=NEW.id OR EXISTS (
                WITH RECURSIVE ancestors AS (
                    SELECT id,parent_id,ARRAY[id] AS walked FROM {schema}.{_FOLDERS}
                    WHERE owner_user_id=NEW.owner_user_id AND id=NEW.parent_id
                    UNION ALL
                    SELECT f.id,f.parent_id,ancestors.walked||f.id
                    FROM ancestors JOIN {schema}.{_FOLDERS} f
                      ON f.id=ancestors.parent_id AND f.owner_user_id=NEW.owner_user_id
                    WHERE NOT f.id=ANY(ancestors.walked)
                )
                SELECT 1 FROM ancestors WHERE id=NEW.id
            ) THEN RAISE EXCEPTION 'personal_folder_cycle' USING ERRCODE='23514'; END IF;
            RETURN NEW;
        END
        $folder$
    """)
    op.execute(
        f"REVOKE ALL ON FUNCTION {schema}.personal_folder_preserve_tree() FROM PUBLIC"
    )
    op.execute(f"""
        CREATE TRIGGER personal_folder_preserve_tree BEFORE INSERT OR UPDATE OF owner_user_id,id,parent_id
        ON {schema}.{_FOLDERS} FOR EACH ROW EXECUTE FUNCTION {schema}.personal_folder_preserve_tree()
    """)


def upgrade() -> None:
    schema = _schema()
    op.create_table(
        _FOLDERS,
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column(
            "owner_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("parent_id", UUID(as_uuid=True)),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("owner_user_id", "id"),
        sa.ForeignKeyConstraint(
            ["owner_user_id", "parent_id"],
            [f"{_FOLDERS}.owner_user_id", f"{_FOLDERS}.id"],
            name="fk_personal_knowledge_folder_parent",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.CheckConstraint(
            f"id<>'{_NIL}'::uuid AND id IS DISTINCT FROM parent_id",
            name="ck_personal_knowledge_folder_id",
        ),
        sa.CheckConstraint(
            "char_length(name) BETWEEN 1 AND 128 AND name=btrim(name) AND name NOT IN ('.','..') "
            "AND name!~'[[:cntrl:]]' AND strpos(name,'/')=0 AND strpos(name,chr(92))=0",
            name="ck_personal_knowledge_folder_name",
        ),
    )
    op.execute(f"""
        CREATE UNIQUE INDEX uq_personal_knowledge_folder_name
        ON {schema}.{_FOLDERS}(owner_user_id,coalesce(parent_id,'{_NIL}'::uuid),name)
    """)
    op.add_column(_DOCUMENTS, sa.Column("folder_id", UUID(as_uuid=True)))
    _migrate_existing_paths(schema)
    # 处理完自引用的历史目录约束后再启用 RLS，避免 ALTER 遇到待处理触发事件。
    op.execute("SET CONSTRAINTS fk_personal_knowledge_folder_parent IMMEDIATE")
    op.execute("SET CONSTRAINTS fk_personal_knowledge_folder_parent DEFERRED")
    op.create_foreign_key(
        "fk_user_library_document_folder",
        _DOCUMENTS,
        _FOLDERS,
        ["owner_user_id", "folder_id"],
        ["owner_user_id", "id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_index(
        "ix_user_library_document_personal_folder",
        _DOCUMENTS,
        ["owner_user_id", "folder_id"],
    )
    _protect_tree(schema)


def downgrade() -> None:
    schema = _schema()
    has_directories = (
        op.get_bind()
        .execute(sa.text(f"SELECT EXISTS(SELECT 1 FROM {schema}.{_FOLDERS})"))
        .scalar_one()
    )
    if has_directories:
        raise RuntimeError("personal_knowledge_folders_prevent_downgrade")
    op.drop_index(
        "ix_user_library_document_personal_folder", table_name=_DOCUMENTS
    )
    op.drop_constraint(
        "fk_user_library_document_folder", _DOCUMENTS, type_="foreignkey"
    )
    op.drop_column(_DOCUMENTS, "folder_id")
    op.drop_table(_FOLDERS)
    op.execute(f"DROP FUNCTION {schema}.personal_folder_preserve_tree()")
