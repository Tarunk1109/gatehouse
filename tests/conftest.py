"""Shared fixtures and helpers for the Gatehouse black-box suite.

Every test talks to the app over HTTP only (BASE_URL). DB access, where a test
needs it, goes through `docker compose exec -T db psql ...` via `psql()`.

Helpers are plain functions so test modules can `from conftest import ...`;
the most common ones are also exposed as fixtures.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

BASE_URL = os.environ.get("BASE_URL", "http://localhost:8080").rstrip("/")
REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKER_TESTS_ENABLED = os.environ.get("GATEHOUSE_DOCKER_TESTS") == "1"

DEFAULT_PASSWORD = "correct-horse-battery-staple"
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
USER_KEYS = {"id", "email", "name", "created_at"}


# --------------------------------------------------------------------------
# pytest hooks
# --------------------------------------------------------------------------

def pytest_collection_modifyitems(config, items):
    if DOCKER_TESTS_ENABLED:
        return
    skip = pytest.mark.skip(
        reason="disruptive docker test; set GATEHOUSE_DOCKER_TESTS=1 to run"
    )
    for item in items:
        if "docker" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def _app_reachable():
    """Fail fast with a clear message if the app is not answering."""
    if not wait_for_health(timeout=10):
        pytest.exit(f"Gatehouse is not healthy at {BASE_URL}/api/health", returncode=3)
    yield


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def new_client(**kwargs) -> httpx.Client:
    kwargs.setdefault("timeout", 30.0)
    return httpx.Client(base_url=BASE_URL, **kwargs)


@pytest.fixture
def client():
    with new_client() as c:
        yield c


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def unique_suffix(n: int = 12) -> str:
    return uuid.uuid4().hex[:n]


def unique_email(prefix: str = "user") -> str:
    return f"{prefix}-{unique_suffix()}@example.com"


def unique_slug(prefix: str = "org") -> str:
    return f"{prefix}-{unique_suffix()}"


def register_user(
    client: httpx.Client,
    email: str | None = None,
    password: str = DEFAULT_PASSWORD,
    name: str | None = None,
) -> tuple[dict, str]:
    """Register a user and return (user, token). Asserts 201."""
    email = email or unique_email()
    name = name or f"User {unique_suffix(6)}"
    r = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "name": name},
    )
    assert r.status_code == 201, f"register failed: {r.status_code} {r.text}"
    body = r.json()
    return body["user"], body["token"]


def login(client: httpx.Client, email: str, password: str = DEFAULT_PASSWORD) -> httpx.Response:
    return client.post("/api/auth/login", json={"email": email, "password": password})


def login_token(client: httpx.Client, email: str, password: str = DEFAULT_PASSWORD) -> str:
    r = login(client, email, password)
    assert r.status_code == 200, f"login failed: {r.status_code} {r.text}"
    return r.json()["token"]


def wait_for_health(timeout: float = 60.0, interval: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{BASE_URL}/api/health", timeout=3.0)
            if r.status_code == 200 and r.json() == {"status": "ok"}:
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


# --------------------------------------------------------------------------
# Assertions
# --------------------------------------------------------------------------

def assert_json(resp: httpx.Response) -> None:
    ctype = resp.headers.get("content-type", "")
    assert ctype.split(";")[0].strip().lower() == "application/json", (
        f"expected application/json, got {ctype!r}: {resp.status_code} {resp.text[:300]}"
    )


def assert_error(resp: httpx.Response, status: int, code: str) -> str:
    """Assert status AND exact envelope {"error": {"code": str, "message": str}}.

    Returns the message.
    """
    assert resp.status_code == status, (
        f"expected {status} {code}, got {resp.status_code}: {resp.text[:500]}"
    )
    assert_json(resp)
    body = resp.json()
    assert isinstance(body, dict) and set(body.keys()) == {"error"}, (
        f"bad error envelope: {resp.text[:500]}"
    )
    err = body["error"]
    assert isinstance(err, dict) and set(err.keys()) == {"code", "message"}, (
        f"bad error object: {resp.text[:500]}"
    )
    assert isinstance(err["code"], str) and isinstance(err["message"], str), (
        f"code/message must be strings: {resp.text[:500]}"
    )
    assert err["code"] == code, f"expected code {code!r}, got {err['code']!r}: {resp.text[:500]}"
    assert err["message"].strip(), f"empty error message: {resp.text[:500]}"
    return err["message"]


def assert_ts(value) -> datetime:
    """Assert a `YYYY-MM-DDTHH:MM:SSZ` timestamp and return it as aware UTC."""
    assert isinstance(value, str) and TS_RE.match(value), f"bad timestamp: {value!r}"
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def assert_user_shape(user, email: str | None = None, name: str | None = None) -> None:
    assert isinstance(user, dict), f"user must be an object: {user!r}"
    assert set(user.keys()) == USER_KEYS, f"user keys must be exactly {USER_KEYS}: {user!r}"
    assert isinstance(user["id"], str) and user["id"], user
    assert isinstance(user["email"], str), user
    assert isinstance(user["name"], str), user
    assert_ts(user["created_at"])
    if email is not None:
        assert user["email"] == email, f"expected email {email!r}, got {user['email']!r}"
    if name is not None:
        assert user["name"] == name, f"expected name {name!r}, got {user['name']!r}"


# --------------------------------------------------------------------------
# Docker / DB helpers
# --------------------------------------------------------------------------

def sql_literal(value: str) -> str:
    """Quote a string as a SQL literal (test-side only; values are test-generated)."""
    return "'" + value.replace("'", "''") + "'"


def docker_compose(*args: str, env: dict | None = None, timeout: float = 180.0) -> str:
    r = subprocess.run(
        ["docker", "compose", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    assert r.returncode == 0, (
        f"docker compose {' '.join(args)} failed ({r.returncode}): {r.stderr.strip()[:1000]}"
    )
    return r.stdout


def psql(sql: str, tuples_only: bool = True) -> str:
    """Run SQL in the db container and return stdout.

    With tuples_only (default) psql runs with -At, so SELECT output is bare
    `|`-separated rows; command tags such as `UPDATE 1` are still printed.
    """
    args = ["exec", "-T", "db", "psql", "-U", "gatehouse", "-d", "gatehouse",
            "-v", "ON_ERROR_STOP=1"]
    if tuples_only:
        args.append("-At")
    args += ["-c", sql]
    return docker_compose(*args, timeout=60.0)
