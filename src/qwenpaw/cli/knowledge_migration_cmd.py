# -*- coding: utf-8 -*-
"""维护命令，盘点和回填一个所有者的已登记个人资料。"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from uuid import UUID

import click
from sqlalchemy.exc import SQLAlchemyError

from ..constant import EnvVarLoader, WORKING_DIR
from ..knowledge_base.delivery_catalog import DeliveryCatalog, DeliveryKind
from ..knowledge_base.legacy_catalog import LegacyLibraryCatalog
from ..persistence.database import DatabaseUnavailableError
from ..persistence.settings import DatabaseConfigurationError


def _run(
    owner_id: UUID, after: UUID | None, limit: int, *, apply: bool
) -> None:
    schema = (
        EnvVarLoader.get_str("QWENPAW_DATABASE_SCHEMA", "qwenpaw")
        .strip()
        .lower()
    )
    catalog = LegacyLibraryCatalog(schema=schema, working_dir=WORKING_DIR)
    try:
        batch = asyncio.run(
            catalog.process(
                owner_user_id=owner_id,
                after_id=after,
                limit=limit,
                apply=apply,
            )
        )
    except (
        DatabaseConfigurationError,
        DatabaseUnavailableError,
        SQLAlchemyError,
    ) as exc:
        raise click.ClickException(
            "知识库盘点或回填无法完成，请检查 PostgreSQL 和数据库版本。"
        ) from exc
    click.echo(
        json.dumps(
            {
                "mode": "backfill" if apply else "scan",
                "counts": Counter(row.status for row in batch.results),
                "registered_bytes": sum(row.size for row in batch.results),
                "new_object_bytes": sum(
                    row.size for row in batch.results if row.object_created
                ),
                "deleted_mappings": batch.deleted,
                "next_after_id": (
                    str(batch.next_after_id) if batch.next_after_id else None
                ),
                "results": [
                    {
                        "legacy_id": str(row.legacy_id),
                        "status": row.status,
                        "size": row.size,
                    }
                    for row in batch.results
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


@click.group("knowledge-migration")
def knowledge_migration_group() -> None:
    """盘点并回填旧个人资料。"""


@knowledge_migration_group.command("scan")
@click.option(
    "--owner-id",
    required=True,
    type=click.UUID,
    help="个人资料所有者的用户 UUID。",
)
@click.option(
    "--after", type=click.UUID, help="继续盘点时传入前一页的 next_after_id。"
)
@click.option(
    "--limit", type=click.IntRange(1, 500), default=100, show_default=True
)
def scan_command(owner_id: UUID, after: UUID | None, limit: int) -> None:
    """只读核对旧登记、文件归属和实际摘要。"""
    _run(owner_id, after, limit, apply=False)


@knowledge_migration_group.command("backfill")
@click.option(
    "--owner-id",
    required=True,
    type=click.UUID,
    help="个人资料所有者的用户 UUID。",
)
@click.option(
    "--after", type=click.UUID, help="继续回填时传入前一页的 next_after_id。"
)
@click.option(
    "--limit", type=click.IntRange(1, 500), default=100, show_default=True
)
@click.option("--yes", is_flag=True, help="确认向当前持久卷和知识目录写入。")
def backfill_command(
    owner_id: UUID, after: UUID | None, limit: int, yes: bool
) -> None:
    """核验原件，将个人资料登记为知识版本。"""
    if not yes:
        raise click.ClickException(
            "回填会写入当前持久卷和数据库，确认后请显式传入 --yes。"
        )
    _run(owner_id, after, limit, apply=True)


def _run_delivery(
    kind: DeliveryKind,
    owner_id: UUID,
    after: UUID | None,
    limit: int,
    *,
    apply: bool,
) -> None:
    schema = (
        EnvVarLoader.get_str("QWENPAW_DATABASE_SCHEMA", "qwenpaw")
        .strip()
        .lower()
    )
    catalog = DeliveryCatalog(schema=schema, working_dir=WORKING_DIR)
    try:
        batch = asyncio.run(
            catalog.process(
                kind=kind,
                owner_user_id=owner_id,
                after_id=after,
                limit=limit,
                apply=apply,
            )
        )
    except (
        DatabaseConfigurationError,
        DatabaseUnavailableError,
        SQLAlchemyError,
    ) as exc:
        raise click.ClickException(
            "历史交付盘点或回填无法完成，请检查 PostgreSQL 和数据库版本。"
        ) from exc
    click.echo(
        json.dumps(
            {
                "mode": "backfill" if apply else "scan",
                "kind": kind,
                "counts": Counter(result.status for result in batch.results),
                "next_after_id": (
                    str(batch.next_after_id) if batch.next_after_id else None
                ),
                "results": [
                    {
                        "source_id": str(result.source_id),
                        "size": result.size,
                        "status": result.status,
                        "document_id": (
                            str(result.document_id)
                            if result.document_id
                            else None
                        ),
                    }
                    for result in batch.results
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


@knowledge_migration_group.command("delivery-scan")
@click.option(
    "--kind", required=True, type=click.Choice(["attachments", "artifacts"])
)
@click.option(
    "--owner-id",
    required=True,
    type=click.UUID,
    help="历史交付所有者的用户 UUID。",
)
@click.option(
    "--after", type=click.UUID, help="继续盘点时传入前一页的 next_after_id。"
)
@click.option(
    "--limit", type=click.IntRange(1, 500), default=100, show_default=True
)
def delivery_scan_command(
    kind: DeliveryKind, owner_id: UUID, after: UUID | None, limit: int
) -> None:
    """只读盘点历史附件或明确交付及其原件。"""
    _run_delivery(kind, owner_id, after, limit, apply=False)


@knowledge_migration_group.command("delivery-backfill")
@click.option(
    "--kind", required=True, type=click.Choice(["attachments", "artifacts"])
)
@click.option(
    "--owner-id",
    required=True,
    type=click.UUID,
    help="历史交付所有者的用户 UUID。",
)
@click.option(
    "--after", type=click.UUID, help="继续回填时传入前一页的 next_after_id。"
)
@click.option(
    "--limit", type=click.IntRange(1, 500), default=100, show_default=True
)
@click.option("--yes", is_flag=True, help="确认向当前持久卷和知识目录写入。")
def delivery_backfill_command(
    kind: DeliveryKind,
    owner_id: UUID,
    after: UUID | None,
    limit: int,
    yes: bool,
) -> None:
    """将已核验的本人历史附件或明确交付登记到个人知识库。"""
    if not yes:
        raise click.ClickException(
            "回填会写入当前持久卷和数据库，确认后请显式传入 --yes。"
        )
    _run_delivery(kind, owner_id, after, limit, apply=True)
