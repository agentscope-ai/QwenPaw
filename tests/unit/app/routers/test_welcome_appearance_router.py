# -*- coding: utf-8 -*-
"""Welcome text stays local to the authenticated profile."""

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qwenpaw.app import auth
from qwenpaw.app.routers import welcome_appearance
from qwenpaw.user_assets.welcome_appearance import WelcomeAppearanceStore

ENDPOINT = "/api/profile/welcome-appearance"
DEFAULTS = {
    "greeting": None,
    "description": None,
    "prompts": None,
    "layout": None,
    "background": None,
}
ALICE = {"Authorization": "Bearer alice-token"}
BOB = {"Authorization": "Bearer bob-token"}


@pytest.fixture(name="appearance_client")
def make_appearance_client(monkeypatch, tmp_path):
    monkeypatch.setenv("QWENPAW_AUTH_ENABLED", "true")
    monkeypatch.setattr(auth, "has_registered_users", lambda: True)
    users = {"alice-token": "alice", "bob-token": "bob"}
    monkeypatch.setattr(auth, "verify_token", users.get)
    config = SimpleNamespace(
        security=SimpleNamespace(allow_no_auth_hosts=[]),
    )
    monkeypatch.setattr(auth, "_get_config_cached", lambda: (config, []))
    monkeypatch.setattr(welcome_appearance, "WORKING_DIR", tmp_path)
    welcome_appearance.appearance_store.cache_clear()
    welcome_appearance.welcome_avatar_store.cache_clear()
    app = FastAPI()
    app.add_middleware(auth.AuthMiddleware)
    app.include_router(welcome_appearance.router, prefix="/api")
    try:
        with TestClient(app) as client:
            yield client
    finally:
        welcome_appearance.appearance_store.cache_clear()
        welcome_appearance.welcome_avatar_store.cache_clear()


def test_welcome_appearance_is_persistent_and_isolated(appearance_client):
    client = appearance_client
    assert client.get(ENDPOINT).status_code == 401
    assert client.put(ENDPOINT, json=DEFAULTS).status_code == 401
    initial = client.get(ENDPOINT, headers=ALICE)
    assert initial.json() == DEFAULTS
    assert initial.headers["Cache-Control"] == "private, no-store"

    alice_text = {
        **DEFAULTS,
        "greeting": "Welcome Alice",
        "prompts": ["Summarize this", "Plan my day"],
    }
    response = client.put(
        ENDPOINT,
        headers=ALICE,
        json={
            "greeting": "  Welcome Alice  ",
            "description": " ",
            "prompts": [" Summarize this ", "Plan my day", "Plan my day"],
        },
    )
    assert response.status_code == 200
    assert response.json() == alice_text

    welcome_appearance.appearance_store.cache_clear()
    assert client.get(ENDPOINT, headers=ALICE).json() == alice_text
    assert client.get(ENDPOINT, headers=BOB).json() == DEFAULTS
    bob_text = {**DEFAULTS, "description": "Bob's dashboard"}
    assert client.put(ENDPOINT, headers=BOB, json=bob_text).json() == bob_text
    assert (
        client.put(ENDPOINT, headers=ALICE, json=DEFAULTS).json() == DEFAULTS
    )
    assert client.get(ENDPOINT, headers=ALICE).json() == DEFAULTS
    assert client.get(ENDPOINT, headers=BOB).json() == bob_text


def test_welcome_appearance_supports_console_without_login(
    appearance_client,
    monkeypatch,
):
    monkeypatch.setenv("QWENPAW_AUTH_ENABLED", "false")
    text = {**DEFAULTS, "greeting": "Local Console"}
    assert appearance_client.put(ENDPOINT, json=text).json() == text
    assert appearance_client.get(ENDPOINT).json() == text

    monkeypatch.setenv("QWENPAW_AUTH_ENABLED", "true")
    assert appearance_client.get(ENDPOINT, headers=ALICE).json() == DEFAULTS


def test_welcome_avatar_history_is_scoped_to_console_login(appearance_client):
    client = appearance_client
    endpoint = f"{ENDPOINT}/avatar"
    data = (
        Path(__file__).resolve().parents[4]
        / "console/public/qwenpaw-avatar.gif"
    ).read_bytes()
    assert client.get(endpoint).status_code == 401
    assert client.post(endpoint, content=data).status_code == 401

    uploaded = client.post(endpoint, content=data, headers=ALICE)
    assert uploaded.status_code == 200
    avatar_id = uploaded.json()["selected"]
    image = client.get(f"{endpoint}/{avatar_id}", headers=ALICE)
    assert image.content == data
    assert image.headers["content-type"] == "image/gif"
    assert image.headers["cache-control"] == "private, no-store"
    assert client.get(endpoint, headers=BOB).json() == {
        "selected": None,
        "history": [],
    }
    assert (
        client.get(f"{endpoint}/{avatar_id}", headers=BOB).status_code == 404
    )
    assert (
        client.put(
            f"{endpoint}/selection",
            headers=BOB,
            json={"image_id": avatar_id},
        ).status_code
        == 404
    )

    selection = f"{endpoint}/selection"
    default = client.put(selection, headers=ALICE, json={"image_id": None})
    assert default.json()["selected"] is None
    assert default.json()["history"][0]["id"] == avatar_id
    reused = client.put(selection, headers=ALICE, json={"image_id": avatar_id})
    assert reused.json()["selected"] == avatar_id
    assert client.get(ENDPOINT, headers=ALICE).json() == DEFAULTS


def test_welcome_layout_persists_and_normalizes_defaults(appearance_client):
    client = appearance_client
    layout = {
        "show_avatar": False,
        "avatar_size": "small",
        "alignment": "left",
        "stacking": "beside",
        "greeting_size": "large",
        "spacing": "compact",
    }
    payload = {**DEFAULTS, "layout": layout}
    assert client.put(ENDPOINT, headers=ALICE, json=payload).json() == payload
    welcome_appearance.appearance_store.cache_clear()
    assert client.get(ENDPOINT, headers=ALICE).json() == payload
    assert client.get(ENDPOINT, headers=BOB).json() == DEFAULTS
    assert (
        client.put(ENDPOINT, headers=ALICE, json={"layout": {}}).json()
        == DEFAULTS
    )
    assert client.get(ENDPOINT, headers=ALICE).json() == DEFAULTS


def test_welcome_background_persists_per_account_and_resets(appearance_client):
    client = appearance_client
    payload = {
        **DEFAULTS,
        "greeting": "Hello",
        "background": {"light": "tint", "dark": "gradient"},
    }
    assert client.put(ENDPOINT, headers=ALICE, json=payload).json() == payload
    welcome_appearance.appearance_store.cache_clear()
    assert client.get(ENDPOINT, headers=ALICE).json() == payload
    assert client.get(ENDPOINT, headers=BOB).json() == DEFAULTS
    payload["background"] = {"light": "plain", "dark": "plain"}
    assert client.put(ENDPOINT, headers=ALICE, json=payload).json() == {
        **DEFAULTS,
        "greeting": "Hello",
    }


def test_welcome_background_normalizes_and_persists_hex_colors(
    appearance_client,
):
    client = appearance_client
    background = {"light": "#12ABCD", "dark": "#abcdef"}
    assert client.put(
        ENDPOINT,
        headers=ALICE,
        json={"background": background},
    ).json() == {
        **DEFAULTS,
        "background": {"light": "#12abcd", "dark": "#abcdef"},
    }
    welcome_appearance.appearance_store.cache_clear()
    assert client.get(ENDPOINT, headers=ALICE).json()["background"] == {
        "light": "#12abcd",
        "dark": "#abcdef",
    }
    assert client.get(ENDPOINT, headers=BOB).json() == DEFAULTS


def test_welcome_appearance_store_reads_previous_schema(tmp_path):
    database = tmp_path / "appearance.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "CREATE TABLE welcome_appearance "
            "(owner TEXT PRIMARY KEY, greeting TEXT, description TEXT)",
        )
        connection.execute(
            "INSERT INTO welcome_appearance VALUES (?, ?, ?)",
            ("alice", "Previous greeting", None),
        )

    for _ in range(2):
        assert WelcomeAppearanceStore(database).get("alice").model_dump() == {
            **DEFAULTS,
            "greeting": "Previous greeting",
        }


@pytest.mark.parametrize(
    "payload",
    [
        {"greeting": "x" * 121},
        {"description": "x" * 401},
        {"prompts": ["x" * 161]},
        {"prompts": [str(index) for index in range(7)]},
        {"prompts": ["first line\nsecond line"]},
        {"prompts": [" "]},
        {"layout": {"alignment": "right"}},
        {"layout": {"avatar_size": "100vw"}},
        {"layout": {"css": "position:fixed"}},
        {"background": {"light": "url(example.test)"}},
        {"background": {"light": "#123"}},
        {"background": {"light": "#12345678"}},
        {"background": {"light": "#123456; color: red"}},
        {"background": {"system": "tint"}},
        {"owner": "bob", "greeting": "Wrong profile"},
    ],
)
def test_welcome_appearance_rejects_invalid_input(appearance_client, payload):
    response = appearance_client.put(ENDPOINT, headers=ALICE, json=payload)
    assert response.status_code == 422
    assert appearance_client.get(ENDPOINT, headers=ALICE).json() == DEFAULTS
