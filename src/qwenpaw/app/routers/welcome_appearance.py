# -*- coding: utf-8 -*-
"""Welcome appearance for an authenticated or local Console profile."""

from functools import lru_cache

from fastapi import Request

from ...constant import WORKING_DIR
from ...user_assets.avatar_routes import avatar_router
from ...user_assets.avatars import AvatarStore
from ...user_assets.welcome_appearance import (
    WelcomeAppearanceStore,
    welcome_appearance_router,
)


def appearance_owner(request: Request) -> str:
    """Use the verified Console login or the shared local profile."""
    username = getattr(request.state, "user", None)
    return f"user:{username}" if username else "console"


@lru_cache(maxsize=1)
def appearance_store() -> WelcomeAppearanceStore:
    return WelcomeAppearanceStore(
        WORKING_DIR / "profile" / "welcome-appearance.sqlite3",
    )


@lru_cache(maxsize=1)
def welcome_avatar_store() -> AvatarStore:
    return AvatarStore(WORKING_DIR / "profile" / "welcome-avatars.sqlite3")


router = welcome_appearance_router(appearance_store, appearance_owner)
router.include_router(
    avatar_router(
        welcome_avatar_store,
        appearance_owner,
        prefix="/avatar",
    ),
)
