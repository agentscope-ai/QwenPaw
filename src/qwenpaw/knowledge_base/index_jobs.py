"""可恢复的正文解析调度，仅在所属用户事务中读取资料。"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import text

from ..persistence.database import database_session, set_request_user

logger = logging.getLogger(__name__)


async def enqueue_index_job(session, schema: str, document, *, force: bool = True) -> None:
    await session.execute(text(
        f'INSERT INTO "{schema}".knowledge_index_jobs AS j '
        "(document_id,owner_user_id,sha256) VALUES (:id,:owner,:sha) "
        "ON CONFLICT(document_id) DO UPDATE SET sha256=EXCLUDED.sha256,state='pending',"
        "claim=NULL,lease_until=NULL,attempts=0,updated_at=now() "
        "WHERE :force OR j.sha256<>EXCLUDED.sha256"
    ), {"id": document.id, "owner": document.owner_user_id, "sha": document.sha256, "force": force})


@dataclass(frozen=True)
class IndexClaim:
    document_id: UUID
    owner_id: UUID
    sha256: str
    token: UUID


class KnowledgeIndexJobs:
    def __init__(self, schema: str, session_factory=database_session, *, lease_seconds=120):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("invalid_database_schema")
        self.schema = schema
        self.table = f'"{schema}".knowledge_index_jobs'
        self.sessions = session_factory
        self.lease_seconds = lease_seconds

    async def claim(self) -> IndexClaim | None:
        token = uuid4()
        async with self.sessions() as db:
            result = await db.execute(text(
                f"WITH candidate AS (SELECT document_id FROM {self.table} "
                "WHERE state='pending' OR (state='running' AND lease_until<=now()) "
                "ORDER BY updated_at,document_id FOR UPDATE SKIP LOCKED LIMIT 1) "
                f"UPDATE {self.table} j SET state='running', claim=:token, attempts=attempts+1,"
                "lease_until=now()+make_interval(secs=>:seconds),updated_at=now() "
                "FROM candidate WHERE j.document_id=candidate.document_id "
                "RETURNING j.document_id,j.owner_user_id,j.sha256"
            ), {"token": token, "seconds": self.lease_seconds})
            row = result.first()
        return IndexClaim(row.document_id, row.owner_user_id, row.sha256, token) if row else None

    async def renew(self, claim: IndexClaim) -> bool:
        async with self.sessions() as db:
            return (await db.execute(text(
                f"UPDATE {self.table} SET lease_until=now()+make_interval(secs=>:seconds) "
                "WHERE document_id=:id AND claim=:token AND state='running' AND lease_until>now() "
                "RETURNING document_id"
            ), {"id": claim.document_id, "token": claim.token, "seconds": self.lease_seconds})).scalar_one_or_none() is not None

    async def finish(self, claim: IndexClaim, *, success: bool) -> bool:
        async with self.sessions() as db:
            return (await db.execute(text(
                f"UPDATE {self.table} SET state=:state,claim=NULL,lease_until=NULL,updated_at=now() "
                "WHERE document_id=:id AND claim=:token AND sha256=:sha "
                "AND state='running' AND lease_until>now() RETURNING document_id"
            ), {"id": claim.document_id, "token": claim.token, "sha": claim.sha256,
                "state": "finished" if success else "failed"})).scalar_one_or_none() is not None

    async def statuses(self, owner_id: UUID) -> dict[UUID, str]:
        async with self.sessions() as db:
            await set_request_user(db, owner_id)
            rows = (await db.execute(text(
                f"SELECT j.document_id,j.state FROM {self.table} j "
                f'JOIN "{self.schema}".user_library_documents d ON d.id=j.document_id '
                "WHERE d.owner_user_id=:owner AND j.owner_user_id=:owner"
            ), {"owner": owner_id})).all()
        return {row.document_id: row.state for row in rows}


class KnowledgeIndexWorker:
    def __init__(self, jobs: KnowledgeIndexJobs, service):
        self.jobs = jobs
        self.service = service

    async def _run(self, claim: IndexClaim) -> None:
        async def execute():
            document = await self.service._repository.get_owned_document(
                owner_user_id=claim.owner_id, document_id=claim.document_id,
            )
            if document is None or document.sha256 != claim.sha256:
                return False
            path = await self.service._document_path(document)
            await asyncio.to_thread(
                self.service._index_store(document.owner_user_id, document.agent_id).repair,
            )
            await asyncio.to_thread(self.service._refresh_search_index, document, path)
            states = await self.service.index_status(owner_user_id=claim.owner_id, agent_key=None, include_jobs=False)
            return any(item["document_id"] == str(document.id) and item["status"] not in {"pending", "unavailable"} for item in states)

        task = asyncio.create_task(execute())
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=self.jobs.lease_seconds / 3)
                if not done and not await self.jobs.renew(claim):
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    return
            success = await task
            await self.jobs.finish(claim, success=success)
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        except Exception:
            logger.exception("knowledge_index_job_failed document_id=%s", claim.document_id)
            await self.jobs.finish(claim, success=False)

    async def serve(self, ready: asyncio.Event) -> None:
        await ready.wait()
        next_cleanup = 0.0
        while True:
            try:
                if time.monotonic() >= next_cleanup:
                    next_cleanup = time.monotonic() + 30
                    await self.service.retry_deletions(limit=10)
                claim = await self.jobs.claim()
                if claim is None:
                    await asyncio.sleep(2)
                else:
                    await self._run(claim)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("knowledge_index_dispatch_failed")
                await asyncio.sleep(5)
