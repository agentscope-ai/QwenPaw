# -*- coding: utf-8 -*-
"""Persist and expose the chat welcome text for a single profile."""

from collections.abc import Callable
from contextlib import closing
from pathlib import Path
import json
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)


class WelcomeAppearance(BaseModel):
    """Optional text overrides; null delegates to the Console's locale."""

    model_config = ConfigDict(extra="forbid")

    greeting: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=120),
    ] | None = None
    description: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=400),
    ] | None = None

    prompts: Annotated[
        list[
            Annotated[
                str,
                StringConstraints(
                    strip_whitespace=True,
                    min_length=1,
                    max_length=160,
                    pattern=r"^[^\r\n]+$",
                ),
            ]
        ],
        Field(max_length=6),
    ] | None = None

    @field_validator("prompts")
    @classmethod
    def normalize_prompts(cls, value: list[str] | None) -> list[str] | None:
        return list(dict.fromkeys(value)) if value else None

    @field_validator("greeting", "description")
    @classmethod
    def empty_as_default(cls, value: str | None) -> str | None:
        return value or None


class WelcomeAppearanceStore:
    """Keep each owner's optional welcome text in one row."""

    def __init__(self, database: Path):
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS welcome_appearance ("
                "owner TEXT PRIMARY KEY, greeting TEXT, description TEXT, "
                "prompts TEXT)",
            )

            columns = conn.execute("PRAGMA table_info(welcome_appearance)")
            if not any(row[1] == "prompts" for row in columns):
                conn.execute(
                    "ALTER TABLE welcome_appearance ADD COLUMN prompts TEXT",
                )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.database, timeout=10)

    def get(self, owner: str) -> WelcomeAppearance:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT greeting, description, prompts FROM welcome_appearance "
                "WHERE owner = ?",
                (owner,),
            ).fetchone()
        if row is None:
            return WelcomeAppearance()
        return WelcomeAppearance(
            greeting=row[0],
            description=row[1],
            prompts=json.loads(row[2]) if row[2] is not None else None,
        )

    def put(self, owner: str, appearance: WelcomeAppearance) -> None:
        with closing(self._connect()) as conn, conn:
            if appearance == WelcomeAppearance():
                conn.execute(
                    "DELETE FROM welcome_appearance WHERE owner = ?",
                    (owner,),
                )
            else:
                conn.execute(
                    "INSERT INTO welcome_appearance "
                    "(owner, greeting, description, prompts) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(owner) DO UPDATE SET "
                    "greeting = excluded.greeting, "
                    "description = excluded.description, "
                    "prompts = excluded.prompts",
                    (
                        owner,
                        appearance.greeting,
                        appearance.description,
                        json.dumps(appearance.prompts)
                        if appearance.prompts
                        else None,
                    ),
                )


def welcome_appearance_router(
    store_provider: Callable[[], WelcomeAppearanceStore],
    owner_dependency: Callable[..., str],
) -> APIRouter:
    """Bind the local Console or Hub identity to the same API contract."""
    router = APIRouter(prefix="/profile/welcome-appearance", tags=["profile"])

    @router.get("")
    def get_appearance(
        response: Response,
        owner: str = Depends(owner_dependency),
        store: WelcomeAppearanceStore = Depends(store_provider),
    ) -> WelcomeAppearance:
        response.headers["Cache-Control"] = "private, no-store"
        return store.get(owner)

    @router.put("")
    def put_appearance(
        appearance: WelcomeAppearance,
        owner: str = Depends(owner_dependency),
        store: WelcomeAppearanceStore = Depends(store_provider),
    ) -> WelcomeAppearance:
        store.put(owner, appearance)
        return appearance

    return router
