# -*- coding: utf-8 -*-
"""Persist and expose the chat welcome preferences for a single profile."""

from collections.abc import Callable
from contextlib import closing
from pathlib import Path
import json
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)


class WelcomeLayout(BaseModel):
    """Supported arrangements of the built-in chat welcome."""

    model_config = ConfigDict(extra="forbid")

    show_avatar: bool = True
    avatar_size: Literal["small", "medium", "large"] = "medium"
    alignment: Literal["center", "left"] = "center"
    stacking: Literal["above", "beside"] = "above"
    greeting_size: Literal["small", "medium", "large"] = "medium"
    spacing: Literal["compact", "comfortable", "spacious"] = "comfortable"


WelcomeBackgroundStyle = (
    Literal["plain", "tint", "gradient"]
    | Annotated[
        str,
        StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$", to_lower=True),
    ]
)


class WelcomeBackground(BaseModel):
    """Welcome backgrounds for the two resolved theme modes."""

    model_config = ConfigDict(extra="forbid")

    light: WelcomeBackgroundStyle = "plain"
    dark: WelcomeBackgroundStyle = "plain"


class WelcomeAppearance(BaseModel):
    """Optional overrides for the localized built-in welcome."""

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

    layout: WelcomeLayout | None = None
    background: WelcomeBackground | None = None

    @field_validator("background")
    @classmethod
    def default_background_as_null(
        cls,
        value: WelcomeBackground | None,
    ) -> WelcomeBackground | None:
        return None if value == WelcomeBackground() else value

    @field_validator("layout")
    @classmethod
    def default_layout_as_null(cls, value: WelcomeLayout | None):
        return None if value == WelcomeLayout() else value

    @field_validator("prompts")
    @classmethod
    def normalize_prompts(cls, value: list[str] | None) -> list[str] | None:
        return list(dict.fromkeys(value)) if value else None

    @field_validator("greeting", "description")
    @classmethod
    def empty_as_default(cls, value: str | None) -> str | None:
        return value or None


class WelcomeAppearanceStore:
    """Keep each owner's optional welcome preferences in one row."""

    def __init__(self, database: Path):
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS welcome_appearance ("
                "owner TEXT PRIMARY KEY, greeting TEXT, description TEXT, "
                "prompts TEXT, layout TEXT, background TEXT)",
            )

            columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(welcome_appearance)",
                )
            }
            for column in ("prompts", "layout", "background"):
                if column not in columns:
                    conn.execute(
                        f"ALTER TABLE welcome_appearance ADD COLUMN {column} TEXT",
                    )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.database, timeout=10)

    def get(self, owner: str) -> WelcomeAppearance:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT greeting, description, prompts, layout, background "
                "FROM welcome_appearance WHERE owner = ?",
                (owner,),
            ).fetchone()
        if row is None:
            return WelcomeAppearance()
        return WelcomeAppearance(
            greeting=row[0],
            description=row[1],
            prompts=json.loads(row[2]) if row[2] is not None else None,
            layout=WelcomeLayout.model_validate_json(row[3])
            if row[3] is not None
            else None,
            background=WelcomeBackground.model_validate_json(row[4])
            if row[4] is not None
            else None,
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
                    "(owner, greeting, description, prompts, layout, background) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(owner) DO UPDATE SET "
                    "greeting = excluded.greeting, "
                    "description = excluded.description, "
                    "prompts = excluded.prompts, "
                    "layout = excluded.layout, "
                    "background = excluded.background",
                    (
                        owner,
                        appearance.greeting,
                        appearance.description,
                        json.dumps(appearance.prompts)
                        if appearance.prompts
                        else None,
                        appearance.layout.model_dump_json()
                        if appearance.layout is not None
                        else None,
                        appearance.background.model_dump_json()
                        if appearance.background is not None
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
