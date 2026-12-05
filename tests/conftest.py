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


# --------------------------------------------------------------------------
# P1: tenancy and catalogue helpers
# --------------------------------------------------------------------------

ORG_KEYS = {"id", "name", "slug", "created_at"}
MEMBER_KEYS = {"user", "role"}
EVENT_KEYS = {
    "id", "org_id", "title", "description", "timezone", "starts_at_local",
    "ends_at_local", "starts_at", "ends_at", "status", "cover_url", "created_at",
}
TICKET_TYPE_KEYS = {
    "id", "event_id", "name", "price_cents", "quantity", "max_per_order",
    "sales_start", "sales_end", "remaining", "created_at",
}
PAGE_KEYS = {"items", "next_cursor"}

DEFAULT_EVENT = {
    "title": "Launch night",
    "description": "A test event",
    "timezone": "America/Toronto",
    "starts_at_local": "2027-06-01T19:00",
    "ends_at_local": "2027-06-01T22:00",
}
DEFAULT_TICKET_TYPE = {"name": "General admission", "price_cents": 2500, "quantity": 100}


def random_id() -> str:
    """A well-formed id that no resource has."""
    return str(uuid.uuid4())


def assert_int(value, what: str = "value") -> int:
    assert type(value) is int, f"{what} must be an integer, got {value!r} ({type(value).__name__})"
    return value


def assert_page(resp: httpx.Response) -> dict:
    """Assert a 200 paginated body {"items": [...], "next_cursor": str|null}."""
    assert resp.status_code == 200, f"expected 200 page, got {resp.status_code}: {resp.text[:500]}"
    assert_json(resp)
    body = resp.json()
    assert isinstance(body, dict) and set(body.keys()) == PAGE_KEYS, f"bad page shape: {resp.text[:500]}"
    assert isinstance(body["items"], list), body
    nc = body["next_cursor"]
    assert nc is None or (isinstance(nc, str) and nc), f"bad next_cursor: {nc!r}"
    return body


def assert_org_shape(org, name: str | None = None, slug: str | None = None, role: str | None = None) -> None:
    keys = ORG_KEYS | ({"role"} if role is not None else set())
    assert isinstance(org, dict) and set(org.keys()) == keys, f"org keys must be {keys}: {org!r}"
    assert isinstance(org["id"], str) and org["id"], org
    assert isinstance(org["name"], str) and isinstance(org["slug"], str), org
    assert_ts(org["created_at"])
    if name is not None:
        assert org["name"] == name, org
    if slug is not None:
        assert org["slug"] == slug, org
    if role is not None:
        assert org["role"] == role, org


def assert_member_shape(member, user_id: str | None = None, role: str | None = None) -> None:
    assert isinstance(member, dict) and set(member.keys()) == MEMBER_KEYS, (
        f"member keys must be {MEMBER_KEYS}: {member!r}"
    )
    assert_user_shape(member["user"])
    assert member["role"] in ("owner", "staff"), member
    if user_id is not None:
        assert member["user"]["id"] == user_id, member
    if role is not None:
        assert member["role"] == role, member


def assert_event_shape(event, org_id: str | None = None, status: str | None = None) -> None:
    assert isinstance(event, dict) and set(event.keys()) == EVENT_KEYS, (
        f"event keys must be {EVENT_KEYS}: {event!r}"
    )
    assert isinstance(event["id"], str) and event["id"], event
    assert event["status"] in ("draft", "published", "cancelled"), event
    for k in ("title", "description", "timezone", "starts_at_local", "ends_at_local"):
        assert isinstance(event[k], str), f"{k}: {event!r}"
    starts = assert_ts(event["starts_at"])
    ends = assert_ts(event["ends_at"])
    assert ends > starts, f"ends_at must be after starts_at: {event!r}"
    assert_ts(event["created_at"])
    assert event["cover_url"] is None or isinstance(event["cover_url"], str), event
    if org_id is not None:
        assert event["org_id"] == org_id, event
    if status is not None:
        assert event["status"] == status, event


def assert_ticket_type_shape(tt, event_id: str | None = None) -> None:
    assert isinstance(tt, dict) and set(tt.keys()) == TICKET_TYPE_KEYS, (
        f"ticket type keys must be {TICKET_TYPE_KEYS}: {tt!r}"
    )
    assert isinstance(tt["id"], str) and tt["id"], tt
    assert isinstance(tt["name"], str), tt
    for k in ("price_cents", "quantity", "max_per_order", "remaining"):
        assert_int(tt[k], k)
    for k in ("sales_start", "sales_end"):
        if tt[k] is not None:
            assert_ts(tt[k])
    assert_ts(tt["created_at"])
    if event_id is not None:
        assert tt["event_id"] == event_id, tt


def create_org(client: httpx.Client, token: str, name: str | None = None,
               slug: str | None = None) -> dict:
    """POST /api/orgs and return the org object. Asserts 201."""
    body = {"name": name or f"Org {unique_suffix(6)}", "slug": slug or unique_slug()}
    r = client.post("/api/orgs", json=body, headers=auth(token))
    assert r.status_code == 201, f"create org failed: {r.status_code} {r.text}"
    return r.json()["org"]


def add_member(client: httpx.Client, owner_token: str, org_id: str, email: str,
               role: str = "staff") -> dict:
    """POST /api/orgs/{id}/members and return {user, role}. Asserts 201."""
    r = client.post(f"/api/orgs/{org_id}/members", json={"email": email, "role": role},
                    headers=auth(owner_token))
    assert r.status_code == 201, f"add member failed: {r.status_code} {r.text}"
    return r.json()


def new_member(client: httpx.Client, owner_token: str, org_id: str,
               role: str = "staff") -> tuple[dict, str]:
    """Register a fresh user, add them to the org, return (user, token)."""
    user, token = register_user(client)
    add_member(client, owner_token, org_id, user["email"], role)
    return user, token


def create_event(client: httpx.Client, token: str, org_id: str, **overrides) -> dict:
    """POST /api/orgs/{id}/events and return the event object. Asserts 201."""
    body = {**DEFAULT_EVENT, **overrides}
    r = client.post(f"/api/orgs/{org_id}/events", json=body, headers=auth(token))
    assert r.status_code == 201, f"create event failed: {r.status_code} {r.text}"
    return r.json()["event"]


def create_ticket_type(client: httpx.Client, token: str, org_id: str, event_id: str,
                       **overrides) -> dict:
    """POST .../ticket-types and return the ticket type object. Asserts 201."""
    body = {**DEFAULT_TICKET_TYPE, **overrides}
    r = client.post(f"/api/orgs/{org_id}/events/{event_id}/ticket-types", json=body,
                    headers=auth(token))
    assert r.status_code == 201, f"create ticket type failed: {r.status_code} {r.text}"
    return r.json()["ticket_type"]


def publish(client: httpx.Client, token: str, org_id: str, event_id: str) -> dict:
    """POST .../publish and return the event object. Asserts 200."""
    r = client.post(f"/api/orgs/{org_id}/events/{event_id}/publish", headers=auth(token))
    assert r.status_code == 200, f"publish failed: {r.status_code} {r.text}"
    return r.json()["event"]


def published_event(client: httpx.Client, token: str, org_id: str,
                    tt: dict | None = None, **event_overrides) -> tuple[dict, dict]:
    """Create an event with one ticket type and publish it. Returns (event, ticket_type)."""
    ev = create_event(client, token, org_id, **event_overrides)
    t = create_ticket_type(client, token, org_id, ev["id"], **(tt or {}))
    return publish(client, token, org_id, ev["id"]), t


def owner_with_org(client: httpx.Client) -> tuple[dict, str, dict]:
    """Register a user and create an org they own. Returns (user, token, org)."""
    user, token = register_user(client)
    return user, token, create_org(client, token)


def walk_pages(client: httpx.Client, path: str, headers: dict | None = None,
               params: dict | None = None, limit: int | None = None,
               max_pages: int = 1000) -> list[dict]:
    """Follow next_cursor until null and return every page body."""
    pages = []
    cursor = None
    for _ in range(max_pages):
        q = dict(params or {})
        if limit is not None:
            q["limit"] = limit
        if cursor is not None:
            q["cursor"] = cursor
        body = assert_page(client.get(path, params=q, headers=headers or {}))
        pages.append(body)
        cursor = body["next_cursor"]
        if cursor is None:
            return pages
    raise AssertionError(f"pagination of {path} did not terminate")


def run_parallel(fn, args_list: list, workers: int | None = None, barrier: bool = True) -> list:
    """Call fn(*args) for each args tuple in its own thread, released together.

    Returns results in the same order as args_list. Exceptions propagate.
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor

    n = len(args_list)
    gate = threading.Barrier(n) if barrier and n > 1 else None

    def call(args):
        if gate is not None:
            gate.wait(timeout=60)
        return fn(*args)

    # With a barrier every call needs its own thread, or the pool deadlocks.
    max_workers = n if gate is not None else (workers or n)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        return list(pool.map(call, args_list))


def map_threads(fn, items: list, workers: int = 16) -> list:
    """Run fn(item) over items with a small thread pool (no barrier), preserving order."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fn, items))


def register_many(n: int, workers: int = 4) -> list[tuple[dict, str]]:
    """Register n fresh users in parallel; returns [(user, token), ...].

    Password hashing is CPU-bound on the server, so a small pool is fastest.
    """
    def one(_):
        with new_client() as c:
            return register_user(c)
    return map_threads(one, list(range(n)), workers=workers)
