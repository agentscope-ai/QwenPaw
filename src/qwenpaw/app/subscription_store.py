# -*- coding: utf-8 -*-
"""Persist subscriptions, deduplicate events and track delivery."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from typing import Literal
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from ..runtime.session_input import (
    ExternalNotice,
    InputSource,
    MAX_NOTICE_BYTES,
    SessionInput,
)
from ..utils.io_utils import run_sync_io
from .chats.models import Address
from .sessions.delivery import MAX_WAITING_NOTICES

_RETENTION = 7 * 86400


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False).encode(),
    ).hexdigest()


class SubscriptionSpec(BaseModel):
    """An event selector and the work or receipt it authorizes."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    source: str = Field(pattern=r"^(plugin|system):[^\s:]+$")
    topic: str = Field(pattern=r"^[\w.-]+$", max_length=128)
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    match: dict[str, str | bool | int | float | None] = Field(
        default_factory=dict,
    )
    target: Literal["session", "inbox"] = "session"
    mode: Literal["inject", "follow_up"] | None = None
    once: bool = False
    expires_at: int | None = Field(default=None, gt=0)

    def expired(self, now: float) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    @model_validator(mode="after")
    def validate_effects(self):
        if self.target == "inbox" and self.mode:
            raise ValueError("Inbox takes no mode")
        return self

    def matches(self, data):
        # JSON booleans and numbers are distinct even though True == 1.
        return all(
            key in data
            and data[key] == expected
            and isinstance(data[key], bool) == isinstance(expected, bool)
            for key, expected in self.match.items()
        )


class Binding(BaseModel):
    id: str = ""
    address: Address
    spec: SubscriptionSpec
    contract: str = ""
    created: float = 0

    def public(self, status="active"):
        return {"id": self.id, "status": status, **self.spec.model_dump()}


class Delivery(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    binding: Binding
    event_id: str
    data: dict
    task_id: str = ""
    parent_id: str | None = None
    event_key: str = ""
    answer: str = ""
    claimed: bool = Field(default=False, exclude=True)
    path: tuple[str, ...] = ()
    created: float = Field(default_factory=time.time)

    def reference(self):
        address, spec = self.binding.address, self.binding.spec
        source = InputSource(
            channel="subscription",
            actor=spec.source,
            sender=spec.topic,
            account=self.binding.id,
            conversation=address.session,
            session_user=address.user,
            event_ids=(self.id,),
        )
        return source, ExternalNotice(topic=spec.topic, data=self.data)

    def expired(self):
        return self.created <= time.time() - _RETENTION


class SubscriptionStore:
    """Journal each eligible destination independently of its siblings.

    The session registry owns ordering and execution. This journal retains
    only outstanding deliveries and short-lived fingerprints for retries.
    """

    def __init__(self, path):
        self.path = path
        self._initialized = False

    def _transaction(self, operation, args):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600)
        db = sqlite3.connect(self.path)
        with closing(db), db:
            db.execute("PRAGMA foreign_keys=ON")
            if not self._initialized:
                db.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS subscriptions (
                        id TEXT PRIMARY KEY, workspace TEXT, source TEXT,
                        topic TEXT, binding TEXT, reserved TEXT);
                    CREATE INDEX IF NOT EXISTS routes
                        ON subscriptions(workspace, source, topic);
                    CREATE TABLE IF NOT EXISTS events (
                        id TEXT PRIMARY KEY, digest TEXT, matched INTEGER,
                        created REAL,
                        wakeup INTEGER DEFAULT 0);
                    CREATE INDEX IF NOT EXISTS expiry ON events(created);
                    CREATE TABLE IF NOT EXISTS gaps (
                        event TEXT REFERENCES events(id) ON DELETE CASCADE,
                        subscription TEXT REFERENCES subscriptions(id)
                            ON DELETE CASCADE,
                        retryable INTEGER DEFAULT 1,
                        PRIMARY KEY (event, subscription));
                    CREATE INDEX IF NOT EXISTS by_target
                        ON gaps(subscription);
                    CREATE TABLE IF NOT EXISTS pending (
                        id TEXT PRIMARY KEY, subscription TEXT, delivery TEXT,
                        created REAL,
                        notified INTEGER DEFAULT 0, workspace TEXT);
                    CREATE INDEX IF NOT EXISTS by_subscription
                        ON pending(subscription);
                    CREATE INDEX IF NOT EXISTS by_destination ON pending(
                        workspace,
                        json_extract(delivery,'$.binding.address.chat'),
                        json_extract(delivery,'$.binding.spec.mode'), created);
                """,
                )
                self._initialized = True
            db.execute("BEGIN IMMEDIATE")
            return operation(db, *args)

    async def run(self, operation, *args):
        return await run_sync_io(self._transaction, operation, args)

    @staticmethod
    def add(db, binding, previous=None):
        if binding.spec.expired(time.time()):
            raise ValueError("Subscription has already expired")
        if previous:
            # Replacing the rule never mutates a queued delivery snapshot.
            binding.id = previous.id
            removed = db.execute(
                "DELETE FROM subscriptions WHERE id=? AND binding=?",
                (previous.id, previous.model_dump_json()),
            )
            if not removed.rowcount:
                raise ValueError("Subscription changed or removed")
        for (raw,) in db.execute(
            "SELECT binding FROM subscriptions "
            "WHERE workspace=? AND source=? AND topic=? "
            "AND reserved IS NULL",
            (
                binding.address.workspace,
                binding.spec.source,
                binding.spec.topic,
            ),
        ):
            existing = Binding.model_validate_json(raw)
            if (
                existing.address == binding.address
                and fingerprint(existing.spec.model_dump())
                == fingerprint(binding.spec.model_dump())
                and existing.contract == binding.contract
            ):
                if previous:
                    raise ValueError(
                        "An identical subscription already exists",
                    )
                return existing.public()
        if not previous:
            # BEGIN IMMEDIATE keeps this lookup and insertion atomic. Queued
            # notices may still refer to a rule after it has been removed.
            binding.id = binding.id or uuid4().hex[:12]
            while db.execute(
                "SELECT 1 FROM subscriptions WHERE id=?1 "
                "UNION ALL SELECT 1 FROM pending WHERE subscription=?1",
                (binding.id,),
            ).fetchone():
                binding.id = uuid4().hex[:12]
        db.execute(
            "INSERT INTO subscriptions VALUES(?,?,?,?,?,NULL)",
            (
                binding.id,
                binding.address.workspace,
                binding.spec.source,
                binding.spec.topic,
                binding.model_dump_json(),
            ),
        )
        return binding.public()

    @staticmethod
    def retire(db):
        """Retire expired rules and settled one-shot subscriptions."""
        now = time.time()
        deadline = None
        retired = []
        for key, raw, reserved in db.execute(
            "SELECT id,binding,reserved FROM subscriptions "
            "WHERE json_extract(binding,'$.spec.expires_at') IS NOT NULL "
            "OR reserved IS NOT NULL",
        ).fetchall():
            spec = Binding.model_validate_json(raw).spec
            spent = (
                reserved
                and not db.execute(
                    "SELECT 1 FROM pending WHERE id=?",
                    (reserved,),
                ).fetchone()
            )
            if spent and not spec.expired(now):
                # Keep failed one-shot receipts visible for the dedup window.
                (failed_at,) = db.execute(
                    "SELECT max(created) FROM gaps JOIN events ON event=id "
                    "WHERE subscription=? AND NOT retryable",
                    (key,),
                ).fetchone()
                if failed_at and failed_at + _RETENTION > now:
                    expires = failed_at + _RETENTION
                    deadline = min(deadline or expires, expires)
                    spent = False
            if spec.expired(now) or spent:
                db.execute("DELETE FROM subscriptions WHERE id=?", (key,))
                retired.append(key)
            elif spec.expires_at and (
                deadline is None or spec.expires_at < deadline
            ):
                deadline = spec.expires_at
        return deadline, retired

    @staticmethod
    def bindings(db, address):
        rows = db.execute(
            "SELECT binding,reserved,EXISTS(SELECT 1 FROM gaps JOIN events "
            "ON events.id=gaps.event "
            "WHERE subscription=subscriptions.id AND created>=?) "
            "FROM subscriptions WHERE workspace=?",
            (time.time() - _RETENTION, address.workspace),
        )
        return [
            (b, reserved, failed)
            for raw, reserved, failed in rows
            if (b := Binding.model_validate_json(raw)).address == address
        ]

    @staticmethod
    def remove(db, address, key):
        row = db.execute(
            "SELECT binding FROM subscriptions WHERE id=?",
            (key,),
        ).fetchone()
        if not row or Binding.model_validate_json(row[0]).address != address:
            return False
        db.execute("DELETE FROM subscriptions WHERE id=?", (key,))
        return True

    @staticmethod
    def remove_chats(db, workspace, deleted):
        """Delete by address because deliveries can outlive subscriptions."""
        args = workspace, json.dumps(list(deleted))
        db.execute(
            "DELETE FROM subscriptions WHERE workspace=? AND "
            "json_extract(binding,'$.address.chat') "
            "IN (SELECT value FROM json_each(?))",
            args,
        )
        db.execute(
            "DELETE FROM pending WHERE workspace=? AND "
            "json_extract(delivery,'$.binding.address.chat') "
            "IN (SELECT value FROM json_each(?))",
            args,
        )

    @staticmethod
    def remove_agent(db, workspace):
        db.execute("DELETE FROM subscriptions WHERE workspace=?", (workspace,))
        db.execute("DELETE FROM pending WHERE workspace=?", (workspace,))

    @staticmethod
    def publish(
        db,
        workspace,
        source,
        topic,
        event_id,
        data,
        contract,
        route,
        path,
        producer=None,
    ):
        now = time.time()
        scope = route.scope if route else ""
        if producer is not None:
            scope = producer
        key = fingerprint([workspace, source, topic, scope, event_id])
        digest = fingerprint(data)
        db.execute("DELETE FROM events WHERE created<?", (now - _RETENTION,))
        row = db.execute(
            "SELECT digest,matched,wakeup FROM events WHERE id=?",
            (key,),
        ).fetchone()
        result = {"event_id": event_id, "matched": 0, "duplicate": bool(row)}
        retry = set()
        if row:
            if row[0] != digest:
                raise ValueError("Event ID already used with different data")
            result["matched"] = row[1]
            if row[2]:
                result["wakeup"] = True
            for target, retryable in db.execute(
                "SELECT subscription,retryable FROM gaps WHERE event=?",
                (key,),
            ):
                if retryable:
                    retry.add(target)
                else:
                    result["failed"] = result.get("failed", 0) + 1
            if not retry:
                return result
        blocked = []
        failed = []
        for (raw,) in db.execute(
            "SELECT binding FROM subscriptions "
            "WHERE workspace=? AND source=? AND topic=? "
            "AND reserved IS NULL",
            (workspace, source, topic),
        ):
            binding = Binding.model_validate_json(raw)
            if retry and binding.id not in retry:
                continue
            if binding.spec.expired(now):
                continue
            if (
                route
                and route.finished_at is not None
                and binding.created > route.finished_at
            ):
                continue
            if producer is not None and producer != fingerprint(
                binding.spec.parameters,
            ):
                continue
            if binding.contract != contract or (
                route and route.address != binding.address
            ):
                continue
            spec = binding.spec
            if binding.id in path or not spec.matches(data):
                continue
            # A private task may supply bounded context, never publish a reply.
            if route and route.private_review and spec.mode != "inject":
                continue
            delivery = Delivery(
                binding=binding,
                event_id=event_id,
                event_key=key,
                data=data,
                task_id=route.task_id if route else "",
                parent_id=route.parent_id if route else None,
                path=path,
                created=now,
            )
            if not retry:
                result["matched"] += 1
            if spec.mode == "inject":
                envelope = SessionInput.for_notice(
                    binding.address.chat,
                    *delivery.reference(),
                )
                if (
                    len(envelope.model_dump_json(exclude_none=True).encode())
                    > MAX_NOTICE_BYTES
                ):
                    failed.append(binding.id)
                    continue
            # Bound each destination independently of subscription churn.
            # Passive notices must not consume the capacity for wakeups.
            (waiting,) = db.execute(
                "SELECT count(*) "
                "FROM pending WHERE workspace=? AND created>=? "
                "AND json_extract(delivery,'$.binding.address.chat')=? "
                "AND json_extract(delivery,'$.binding.spec.mode') IS ?",
                (workspace, now - _RETENTION, binding.address.chat, spec.mode),
            ).fetchone()
            if waiting >= MAX_WAITING_NOTICES:
                blocked.append(binding.id)
                continue
            db.execute(
                "INSERT INTO pending VALUES(?,?,?,?,0,?)",
                (
                    delivery.id,
                    binding.id,
                    delivery.model_dump_json(),
                    now,
                    workspace,
                ),
            )
            if spec.once:
                # Reserve in the enqueue transaction so concurrent publishers
                # cannot both hand off a result to the same one-shot rule.
                db.execute(
                    "UPDATE subscriptions SET reserved=? WHERE id=?",
                    (delivery.id, binding.id),
                )
            if spec.mode == "follow_up":
                result["wakeup"] = True
        if retry:
            db.execute("DELETE FROM gaps WHERE event=? AND retryable", (key,))
            if result.get("wakeup"):
                db.execute("UPDATE events SET wakeup=1 WHERE id=?", (key,))
        else:
            db.execute(
                "INSERT INTO events VALUES(?,?,?,?,?)",
                (
                    key,
                    digest,
                    result["matched"],
                    now,
                    bool(result.get("wakeup")),
                ),
            )
        if blocked or failed:
            # A producer can replay the original ID without resending to
            # healthy subscribers or exposing the event to new subscribers.
            db.executemany(
                "INSERT INTO gaps VALUES(?,?,?)",
                [(key, target, 1) for target in blocked]
                + [(key, target, 0) for target in failed],
            )
        if blocked:
            result["deferred"] = len(blocked)
        if failed:
            result["failed"] = result.get("failed", 0) + len(failed)
        return result

    @staticmethod
    def save_answer(db, delivery):
        return db.execute(
            "UPDATE pending SET delivery=? WHERE id=?",
            (delivery.model_dump_json(), delivery.id),
        ).rowcount

    @staticmethod
    def reject(db, delivery):
        """A denied candidate can release only its own one-shot reservation."""
        if delivery.binding.spec.once and not delivery.claimed:
            db.execute(
                "UPDATE subscriptions SET reserved=NULL "
                "WHERE id=? AND reserved=?",
                (delivery.binding.id, delivery.id),
            )
        db.execute("DELETE FROM pending WHERE id=?", (delivery.id,))

    @staticmethod
    def watch_workspaces(db, sources):
        return {
            workspace
            for source, topic in sources
            for (workspace,) in db.execute(
                "SELECT DISTINCT workspace FROM subscriptions "
                "WHERE source=? AND topic=? "
                "AND reserved IS NULL",
                (source, topic),
            )
        }

    @staticmethod
    def producers(db, workspace, sources):
        return [
            Binding.model_validate_json(raw)
            for source, topic in sources
            for (raw,) in db.execute(
                "SELECT binding FROM subscriptions "
                "WHERE workspace=? AND source=? AND topic=? "
                "AND reserved IS NULL",
                (workspace, source, topic),
            )
        ]

    @staticmethod
    def workspaces(db):
        return {
            row[0]
            for row in db.execute("SELECT DISTINCT workspace FROM pending")
        }

    @staticmethod
    def pending(db, workspace=None, admitted=frozenset()):
        """Return live IDs for revocation and decode only unclaimed inputs."""
        db.execute(
            "DELETE FROM pending WHERE created<?",
            (time.time() - _RETENTION,),
        )
        query = "SELECT id,delivery,notified FROM pending"
        args = ()
        if workspace is not None:
            query += " WHERE workspace=?"
            args = (workspace,)
        retained = set()
        waiting = []
        for key, raw, claimed in db.execute(query + " ORDER BY rowid", args):
            if key not in admitted:
                delivery = Delivery.model_validate_json(raw)
                delivery.claimed = bool(claimed)
                waiting.append(delivery)
            retained.add(key)
        return retained, waiting

    @staticmethod
    def claim_effect(db, key):
        return (
            db.execute(
                "UPDATE pending SET notified=1 WHERE id=? AND notified=0",
                (key,),
            ).rowcount
            > 0
        )

    @staticmethod
    def finish(db, key, status=None):
        """Keep committed answers until delivery to Inbox succeeds."""
        if status == "failed":
            # A failed turn may have run tools. Show a gap, never retry it.
            db.execute(
                "INSERT OR IGNORE INTO gaps SELECT e.id,s.id,0 FROM pending p "
                "JOIN events e ON e.id=json_extract(p.delivery,'$.event_key') "
                "JOIN subscriptions s ON s.id=p.subscription "
                "AND json_extract(s.binding,'$.created')"
                "=json_extract(p.delivery,'$.binding.created') "
                "WHERE p.id=? AND json_extract(p.delivery,'$.answer')=''",
                (key,),
            )
        query = "DELETE FROM pending WHERE id=?"
        if status is not None:
            query += " AND json_extract(delivery,'$.answer')=''"
        return db.execute(query, (key,)).rowcount > 0
