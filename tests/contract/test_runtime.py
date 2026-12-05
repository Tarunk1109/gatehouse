"""Runtime contract: R1, R2, R3, R4, R8.

Note (R2): only "data survives `docker compose restart`" is tested; the
`down -v` reset half is not, because it would wipe the stack under other tests.
"""

from __future__ import annotations

import os
import uuid

import pytest

from conftest import (
    DEFAULT_PASSWORD,
    assert_error,
    assert_json,
    assert_user_shape,
    auth,
    docker_compose,
    login,
    new_client,
    register_user,
    unique_email,
    wait_for_health,
)

ENV_VARS = ("ORDER_HOLD_SECONDS", "WEBHOOK_RETRY_BASE_SECONDS", "WEBHOOK_ALLOWED_HOSTS")
# Every variable docker-compose.yml passes through from the host to the app.
COMPOSE_VARS = ENV_VARS + ("WEB_CONCURRENCY", "ENABLE_DOCS")


# --------------------------------------------------------------------------
# R1
# --------------------------------------------------------------------------

def test_health_ready(client):
    r = client.get("/api/health")
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert_json(r)
    assert r.json() == {"status": "ok"}


# --------------------------------------------------------------------------
# R2
# --------------------------------------------------------------------------

@pytest.mark.docker
def test_restart_persists():
    with new_client() as c:
        email = unique_email("persist")
        user, _ = register_user(c, email=email)

    docker_compose("restart", "app")
    assert wait_for_health(timeout=60), "app not healthy within 60 s of restart"

    with new_client() as c:
        r = login(c, email, DEFAULT_PASSWORD)
        assert r.status_code == 200, f"login after restart: {r.status_code} {r.text}"
        assert r.json()["user"]["id"] == user["id"]


# --------------------------------------------------------------------------
# R3
# --------------------------------------------------------------------------

def _clean_env(**overrides) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in COMPOSE_VARS}
    env.update(overrides)
    return env


def _printenv(var: str, env: dict | None = None) -> str:
    return docker_compose("exec", "-T", "app", "printenv", var, env=env).rstrip("\r\n")


def _running_config() -> dict:
    """The values the running app container was started with (all of COMPOSE_VARS are set)."""
    return {var: _printenv(var) for var in COMPOSE_VARS}


def _recreate_app(env: dict, label: str) -> None:
    docker_compose("up", "-d", "app", env=env)
    assert wait_for_health(timeout=60), f"app not healthy after {label}"


@pytest.mark.docker
def test_env_override():
    snapshot = _running_config()
    try:
        # Defaults come from docker-compose.yml.
        _recreate_app(_clean_env(), "defaults")
        assert _printenv("ORDER_HOLD_SECONDS") == "600"
        assert _printenv("WEBHOOK_RETRY_BASE_SECONDS") == "2"
        assert _printenv("WEBHOOK_ALLOWED_HOSTS") == ""

        _recreate_app(_clean_env(ORDER_HOLD_SECONDS="2"), "override")
        assert _printenv("ORDER_HOLD_SECONDS") == "2"
    finally:
        # Put back exactly the configuration later tests were started with.
        _recreate_app(_clean_env(**snapshot), "restore")

    assert _running_config() == snapshot


@pytest.mark.docker
def test_env_override_restores_running_config():
    """Regression: the override test must not leave an empty WEBHOOK_ALLOWED_HOSTS (or any other
    changed passthrough variable) behind for the tests that run after it."""
    before = _running_config()
    marker = "restore-check.invalid"
    try:
        _recreate_app(_clean_env(**{**before, "WEBHOOK_ALLOWED_HOSTS": marker}), "marker")
        test_env_override()
        assert _running_config() == {**before, "WEBHOOK_ALLOWED_HOSTS": marker}
    finally:
        _recreate_app(_clean_env(**before), "restore")
    assert _running_config() == before


# --------------------------------------------------------------------------
# R4
# --------------------------------------------------------------------------

def test_error_envelope_all(client):
    # Unknown routes, inside and outside /api.
    assert_error(client.get("/api/does-not-exist"), 404, "not_found")
    assert_error(client.get("/api/auth/nope"), 404, "not_found")
    assert_error(client.get("/does-not-exist"), 404, "not_found")
    assert_error(client.post("/api/does-not-exist", json={}), 404, "not_found")

    # Wrong method on a known route.
    assert_error(client.delete("/api/health"), 404, "not_found")
    assert_error(client.post("/api/health", json={}), 404, "not_found")
    assert_error(client.get("/api/auth/register"), 404, "not_found")
    assert_error(client.get("/api/auth/login"), 404, "not_found")
    assert_error(client.put("/api/me", json={}), 404, "not_found")

    # 401
    assert_error(client.get("/api/me"), 401, "unauthenticated")
    assert_error(client.get("/api/me", headers=auth("garbage")), 401, "unauthenticated")
    assert_error(client.post("/api/auth/logout"), 401, "unauthenticated")

    # 400
    assert_error(
        client.post("/api/auth/register", content=b"{not json",
                    headers={"Content-Type": "application/json"}),
        400, "validation_error",
    )
    assert_error(client.post("/api/auth/login", json={}), 400, "validation_error")

    # 401 on bad login
    assert_error(
        client.post("/api/auth/login",
                    json={"email": unique_email("nobody"), "password": DEFAULT_PASSWORD}),
        401, "unauthenticated",
    )

    # 409
    email = unique_email("dup")
    register_user(client, email=email)
    assert_error(
        client.post("/api/auth/register",
                    json={"email": email, "password": DEFAULT_PASSWORD, "name": "Dup"}),
        409, "email_taken",
    )


# --------------------------------------------------------------------------
# R8
# --------------------------------------------------------------------------

def test_ids_are_uuid4(client):
    ids = set()
    tokens = set()
    for _ in range(5):
        user, token = register_user(client)
        assert_user_shape(user)
        parsed = uuid.UUID(user["id"])
        assert parsed.version == 4, f"id is not uuid4: {user['id']}"
        assert str(parsed) == user["id"], f"id not canonical lowercase uuid: {user['id']}"
        ids.add(user["id"])
        # Tokens are also unguessable: at least 128 bits of encoded entropy.
        assert isinstance(token, str) and len(token) >= 22, f"token too short: {len(token)}"
        tokens.add(token)
    assert len(ids) == 5
    assert len(tokens) == 5
