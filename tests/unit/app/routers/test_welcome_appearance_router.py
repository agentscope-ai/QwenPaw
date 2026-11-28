# -*- coding: utf-8 -*-
"""Welcome text stays local to the authenticated profile."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qwenpaw.app import auth
from qwenpaw.app.routers import welcome_appearance

ENDPOINT = "/api/profile/welcome-appearance"
DEFAULTS = {"greeting": None, "description": None}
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
    app = FastAPI()
    app.add_middleware(auth.AuthMiddleware)
    app.include_router(welcome_appearance.router, prefix="/api")
    try:
        with TestClient(app) as client:
            yield client
    finally:
        welcome_appearance.appearance_store.cache_clear()


def test_welcome_appearance_is_persistent_and_isolated(appearance_client):
    client = appearance_client
    assert client.get(ENDPOINT).status_code == 401
    assert client.put(ENDPOINT, json=DEFAULTS).status_code == 401
    initial = client.get(ENDPOINT, headers=ALICE)
    assert initial.json() == DEFAULTS
    assert initial.headers["Cache-Control"] == "private, no-store"

    alice_text = {"greeting": "Welcome Alice", "description": None}
    response = client.put(
        ENDPOINT,
        headers=ALICE,
        json={"greeting": "  Welcome Alice  ", "description": " "},
    )
    assert response.status_code == 200
    assert response.json() == alice_text

    welcome_appearance.appearance_store.cache_clear()
    assert client.get(ENDPOINT, headers=ALICE).json() == alice_text
    assert client.get(ENDPOINT, headers=BOB).json() == DEFAULTS
    bob_text = {"greeting": None, "description": "Bob's dashboard"}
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
    text = {"greeting": "Local Console", "description": None}
    assert appearance_client.put(ENDPOINT, json=text).json() == text
    assert appearance_client.get(ENDPOINT).json() == text

    monkeypatch.setenv("QWENPAW_AUTH_ENABLED", "true")
    assert appearance_client.get(ENDPOINT, headers=ALICE).json() == DEFAULTS


@pytest.mark.parametrize(
    "payload",
    [
        {"greeting": "x" * 121},
        {"description": "x" * 401},
        {"owner": "bob", "greeting": "Wrong profile"},
    ],
)
def test_welcome_appearance_rejects_invalid_input(appearance_client, payload):
    response = appearance_client.put(ENDPOINT, headers=ALICE, json=payload)
    assert response.status_code == 422
    assert appearance_client.get(ENDPOINT, headers=ALICE).json() == DEFAULTS
