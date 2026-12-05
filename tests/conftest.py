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
    "team_id",  # Addendum A: on every event object, null for no team (DECISIONS 51)
}
EVENT_KEYS |= {"tax_rate_bps"}  # Addendum B (DECISIONS 89/90)
TICKET_TYPE_KEYS = {
    "id", "event_id", "name", "price_cents", "quantity", "max_per_order",
    "sales_start", "sales_end", "remaining", "created_at",
}
TICKET_TYPE_KEYS |= {"fee_cents", "seated"}  # Addendum B (DECISIONS 89/90)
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
    assert event["team_id"] is None or (isinstance(event["team_id"], str) and event["team_id"]), event
    if org_id is not None:
        assert event["org_id"] == org_id, event
    if status is not None:
        assert event["status"] == status, event


def assert_ticket_type_shape(tt, event_id: str | None = None) -> None:
    assert type(tt["seated"]) is bool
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


# --------------------------------------------------------------------------
# P2: orders core helpers
# --------------------------------------------------------------------------

GOOD_CARD = "4242424242424242"
DECLINED_CARD = "4000000000000002"
ORDER_KEYS = {
    "id", "event_id", "user_id", "status", "items", "total_cents", "expires_at",
    "paid_at", "card_last4", "created_at",
}
ORDER_KEYS |= {"subtotal_cents", "discount_cents", "fees_cents", "tax_cents"}  # Addendum B (DECISIONS 89/90)
ORDER_KEYS |= {"promo_code"}  # Addendum B PB2: upper-case code or null (DECISIONS 103)
ORDER_ITEM_KEYS = {"ticket_type_id", "quantity", "unit_price_cents"}
ORDER_ITEM_KEYS |= {"unit_discount_cents", "unit_fee_cents", "unit_tax_cents", "seats"}  # Addendum B (DECISIONS 89/90)
TICKET_KEYS = {
    "id", "order_id", "event_id", "ticket_type_id", "holder_email", "holder_name",
    "code", "price_cents", "status", "checked_in_at", "created_at",
}
TICKET_KEYS |= {"price_paid_cents", "fee_cents", "tax_cents", "refunded_cents"}  # Addendum B (DECISIONS 89/90)
TICKET_KEYS |= {"transfer_count", "seat"}  # Addendum B PB3: 0 for a ticket never transferred (DECISIONS 108)
# GET /me/orders items are order objects plus the order's tickets (DECISIONS 111).
ME_ORDER_KEYS = ORDER_KEYS | {"tickets"}
MAX_TRANSFERS = 3
ORDER_STATUSES = {"pending", "paid", "cancelled", "expired", "partially_refunded", "refunded"}
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{22,}$")
ORDER_HOLD_SECONDS = int(os.environ.get("ORDER_HOLD_SECONDS", "600"))

# Events used for selling start far in the future so the sales window is open
# whatever the wall clock says; already-started events use these past times.
FUTURE_EVENT = {"starts_at_local": "2030-06-01T19:00", "ends_at_local": "2030-06-01T22:00"}
PAST_EVENT = {"timezone": "UTC", "starts_at_local": "2020-01-01T10:00",
              "ends_at_local": "2020-01-01T12:00"}


def idem_key(prefix: str = "k") -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def lines(*pairs) -> list[dict]:
    """lines((tt, 2), (tt_id, 1)) -> [{"ticket_type_id": ..., "quantity": ...}, ...].

    Each tt may be a ticket type object or an id string.
    """
    out = []
    for tt, q in pairs:
        out.append({"ticket_type_id": tt["id"] if isinstance(tt, dict) else tt, "quantity": q})
    return out


def post_order(client: httpx.Client, token: str | None, event_id: str, items,
               key: str | bytes | None = "auto", body=None) -> httpx.Response:
    """POST /api/events/{id}/orders. key="auto" sends a fresh key, None sends none."""
    headers = auth(token) if token else {}
    if key == "auto":
        key = idem_key()
    if key is not None:
        headers["Idempotency-Key"] = key
    payload = {"items": items} if body is None else body
    return client.post(f"/api/events/{event_id}/orders", json=payload, headers=headers)


def create_order(client: httpx.Client, token: str, event_id: str, items,
                 key: str | None = "auto") -> dict:
    """Create an order and return the 201 body {order, tickets}."""
    r = post_order(client, token, event_id, items, key=key)
    assert r.status_code == 201, f"create order failed: {r.status_code} {r.text}"
    return r.json()


def pay_order(client: httpx.Client, token: str | None, order_id: str,
              card=GOOD_CARD) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.post(f"/api/orders/{order_id}/pay", json={"card_number": card}, headers=headers)


def cancel_order(client: httpx.Client, token: str | None, order_id: str) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.post(f"/api/orders/{order_id}/cancel", headers=headers)


def get_order(client: httpx.Client, token: str | None, order_id: str) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.get(f"/api/orders/{order_id}", headers=headers)


def paid_order(client: httpx.Client, token: str, event_id: str, items) -> dict:
    """Create and pay an order; return the pay body {order, tickets}."""
    oid = create_order(client, token, event_id, items)["order"]["id"]
    r = pay_order(client, token, oid)
    assert r.status_code == 200, f"pay failed: {r.status_code} {r.text}"
    return r.json()


def order_item(tt, quantity: int, unit_price: int, discount: int = 0, fee: int = 0,
               tax: int = 0) -> dict:
    """The expected order item object (DECISIONS 38, 90). tt is a ticket type or an id."""
    return {"ticket_type_id": tt["id"] if isinstance(tt, dict) else tt, "quantity": quantity,
            "unit_price_cents": unit_price, "unit_discount_cents": discount,
            "unit_fee_cents": fee, "unit_tax_cents": tax, "seats": None}


def assert_order_shape(order, status: str | None = None, event_id: str | None = None,
                       user_id: str | None = None) -> None:
    assert isinstance(order, dict) and set(order.keys()) == ORDER_KEYS, (
        f"order keys must be {ORDER_KEYS}: {order!r}"
    )
    assert isinstance(order["id"], str) and UUID4_RE.match(order["id"]), order
    assert order["status"] in ORDER_STATUSES, order
    assert_int(order["total_cents"], "total_cents")
    assert isinstance(order["items"], list) and order["items"], order
    for it in order["items"]:
        assert isinstance(it, dict) and set(it.keys()) == ORDER_ITEM_KEYS, f"bad item {it!r}"
        assert isinstance(it["ticket_type_id"], str)
        assert_int(it["quantity"], "quantity")
        for k in ORDER_ITEM_KEYS - {"ticket_type_id", "seats"}:
            assert_int(it[k], k)
        assert it["seats"] is None or (isinstance(it["seats"], list)
            and len(it["seats"]) == it["quantity"] and len(set(it["seats"])) == it["quantity"])
    # Addendum B: each money field is the sum over items; total = subtotal - discount + fees + tax.
    its = order["items"]
    for field, unit in (("subtotal_cents", "unit_price_cents"), ("discount_cents", "unit_discount_cents"),
                        ("fees_cents", "unit_fee_cents"), ("tax_cents", "unit_tax_cents")):
        assert_int(order[field], field)
        assert order[field] == sum(i["quantity"] * i[unit] for i in its), (field, order)
    assert order["total_cents"] == (order["subtotal_cents"] - order["discount_cents"]
                                    + order["fees_cents"] + order["tax_cents"]), order
    for k in ("expires_at", "paid_at"):
        if order[k] is not None:
            assert_ts(order[k])
    assert order["card_last4"] is None or isinstance(order["card_last4"], str), order
    pc = order["promo_code"]  # PB2 (DECISIONS 103)
    assert pc is None or (isinstance(pc, str) and PROMO_CODE_RE.match(pc)), f"bad promo_code {pc!r}"
    assert_ts(order["created_at"])
    if status is not None:
        assert order["status"] == status, order
    if event_id is not None:
        assert order["event_id"] == event_id, order
    if user_id is not None:
        assert order["user_id"] == user_id, order


def assert_ticket_shape(ticket, order_id: str | None = None, holder: dict | None = None,
                        code_hidden: bool | None = False) -> None:
    """Assert a ticket object.

    code_hidden=False: `code` must be present (the default, for holders and org members).
    code_hidden=True: `code` must be absent (a buyer's view of a ticket someone else now
    holds, DECISIONS 110). code_hidden=None: either.
    """
    has_code = isinstance(ticket, dict) and "code" in ticket
    if code_hidden is None:
        want = TICKET_KEYS if has_code else TICKET_KEYS - {"code"}
    else:
        want = TICKET_KEYS - {"code"} if code_hidden else TICKET_KEYS
    assert isinstance(ticket, dict) and set(ticket.keys()) == want, (
        f"ticket keys must be {want}: {ticket!r}"
    )
    assert isinstance(ticket["id"], str) and UUID4_RE.match(ticket["id"]), ticket
    if "code" in want:
        assert isinstance(ticket["code"], str) and CODE_RE.match(ticket["code"]), ticket
    assert ticket["seat"] is None or (isinstance(ticket["seat"], str) and re.fullmatch(r"[A-Za-z0-9-]{1,10}", ticket["seat"]))
    assert_int(ticket["transfer_count"], "transfer_count")                      # DECISIONS 108
    assert 0 <= ticket["transfer_count"] <= MAX_TRANSFERS, ticket
    assert ticket["status"] in ("valid", "void", "checked_in"), ticket
    assert_int(ticket["price_cents"], "price_cents")
    for k in ("price_paid_cents", "fee_cents", "tax_cents"):
        assert_int(ticket[k], k)
    assert ticket["price_cents"] == ticket["price_paid_cents"], ticket  # DECISIONS 89
    if ticket["status"] == "void":
        assert_int(ticket["refunded_cents"], "refunded_cents")
    else:
        assert ticket["refunded_cents"] is None, ticket
    if ticket["checked_in_at"] is not None:
        assert_ts(ticket["checked_in_at"])
    assert_ts(ticket["created_at"])
    if order_id is not None:
        assert ticket["order_id"] == order_id, ticket
    if holder is not None:
        assert ticket["holder_email"] == holder["email"], ticket
        assert ticket["holder_name"] == holder["name"], ticket


def sale_event(client: httpx.Client, token: str, org_id: str, tts: list[dict] | None = None,
               **event_overrides) -> tuple[dict, list[dict]]:
    """Create an event (default: far future) with the given ticket types, publish it.

    Returns (event, [ticket_type, ...]) with ticket types in creation order.
    """
    ev = create_event(client, token, org_id, **{**FUTURE_EVENT, **event_overrides})
    made = [create_ticket_type(client, token, org_id, ev["id"], **spec) for spec in (tts or [{}])]
    return publish(client, token, org_id, ev["id"]), made


def public_remaining(client: httpx.Client, event_id: str) -> dict:
    """{ticket_type_id: remaining} from the public event detail."""
    r = client.get(f"/api/events/{event_id}")
    assert r.status_code == 200, f"public detail: {r.status_code} {r.text}"
    return {t["id"]: t["remaining"] for t in r.json()["ticket_types"]}


def member_remaining(client: httpx.Client, token: str, org_id: str, event_id: str) -> dict:
    """{ticket_type_id: remaining} from the member event detail."""
    r = client.get(f"/api/orgs/{org_id}/events/{event_id}", headers=auth(token))
    assert r.status_code == 200, f"member detail: {r.status_code} {r.text}"
    return {t["id"]: t["remaining"] for t in r.json()["ticket_types"]}


def _uuid_lit(value: str) -> str:
    assert UUID4_RE.match(value), f"not a uuid: {value!r}"
    return sql_literal(value)


def ledger_rows(order_id: str) -> list[tuple[str, int]]:
    """[(type, amount_cents), ...] ledger entries for one order, from the DB."""
    out = psql(f"SELECT type, amount_cents FROM ledger_entries WHERE order_id = {_uuid_lit(order_id)} "
               "ORDER BY type, amount_cents")
    rows = []
    for line in out.splitlines():
        if line.strip():
            t, a = line.split("|")
            rows.append((t, int(a)))
    return rows


def db_ticket_count(order_id: str) -> int:
    return int(psql(f"SELECT count(*) FROM tickets WHERE order_id = {_uuid_lit(order_id)}").strip())


def backdate_order(order_id: str) -> None:
    """Move an order's expires_at into the past (instead of waiting the hold out)."""
    out = psql(f"UPDATE orders SET expires_at = now() - interval '1 second' "
               f"WHERE id = {_uuid_lit(order_id)}")
    assert "UPDATE 1" in out, out


def reconcile_rows() -> list[str]:
    """Run scripts/reconcile.sql in the db container; return the non-empty output lines.

    Zero rows means the ledger and inventory invariants hold.
    """
    sql = (REPO_ROOT / "scripts" / "reconcile.sql").read_text()
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "db", "psql", "-U", "gatehouse", "-d", "gatehouse",
         "-At", "-v", "ON_ERROR_STOP=1"],
        input=sql, cwd=REPO_ROOT, capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, f"reconcile.sql failed ({r.returncode}): {r.stderr.strip()[:1000]}"
    return [line for line in r.stdout.splitlines() if line.strip()]


# --------------------------------------------------------------------------
# Addendum A (teams) helpers
# --------------------------------------------------------------------------

TEAM_KEYS = {"id", "org_id", "name", "parent_team_id", "created_at"}
TEAM_MEMBER_KEYS = {"user", "role"}
TEAM_ADD_KEYS = {"team_id", "user", "role"}
MAX_TEAM_DEPTH = 5


def assert_team_shape(team, org_id: str | None = None, name: str | None = None,
                      parent: str | None | type(...) = ...) -> None:
    """Assert a team object {id, org_id, name, parent_team_id, created_at} (DECISIONS 51)."""
    assert isinstance(team, dict) and set(team.keys()) == TEAM_KEYS, (
        f"team keys must be {TEAM_KEYS}: {team!r}"
    )
    assert isinstance(team["id"], str) and UUID4_RE.match(team["id"]), team
    assert isinstance(team["name"], str) and team["name"], team
    assert team["parent_team_id"] is None or isinstance(team["parent_team_id"], str), team
    assert_ts(team["created_at"])
    if org_id is not None:
        assert team["org_id"] == org_id, team
    if name is not None:
        assert team["name"] == name, team
    if parent is not ...:
        assert team["parent_team_id"] == parent, team


def assert_team_member_shape(item, user_id: str | None = None, role: str | None = None) -> None:
    """A team member list item {user, role} with role lead or member."""
    assert isinstance(item, dict) and set(item.keys()) == TEAM_MEMBER_KEYS, (
        f"team member keys must be {TEAM_MEMBER_KEYS}: {item!r}"
    )
    assert_user_shape(item["user"])
    assert item["role"] in ("lead", "member"), item
    if user_id is not None:
        assert item["user"]["id"] == user_id, item
    if role is not None:
        assert item["role"] == role, item


def team_url(org_id: str, team_id: str | None = None, suffix: str = "") -> str:
    base = f"/api/orgs/{org_id}/teams"
    return base + (f"/{team_id}" if team_id else "") + suffix


def post_team(client: httpx.Client, token: str | None, org_id: str, name: str = "Team",
              parent: str | None | type(...) = ..., body=None) -> httpx.Response:
    """POST /api/orgs/{o}/teams. parent=... omits parent_team_id; None sends null."""
    if body is None:
        body = {"name": name}
        if parent is not ...:
            body["parent_team_id"] = parent
    headers = auth(token) if token else {}
    return client.post(team_url(org_id), json=body, headers=headers)


def create_team(client: httpx.Client, token: str, org_id: str, name: str | None = None,
                parent: str | None = None) -> dict:
    """Create a team (root unless parent is given) and return the team object. Asserts 201."""
    r = post_team(client, token, org_id, name or f"Team {unique_suffix(6)}",
                  parent if parent is not None else ...)
    assert r.status_code == 201, f"create team failed: {r.status_code} {r.text}"
    team = r.json()["team"]
    assert_team_shape(team, org_id=org_id, parent=parent)
    return team


def patch_team(client: httpx.Client, token: str | None, org_id: str, team_id: str,
               body) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.patch(team_url(org_id, team_id), json=body, headers=headers)


def delete_team(client: httpx.Client, token: str | None, org_id: str, team_id: str) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.delete(team_url(org_id, team_id), headers=headers)


def post_team_member(client: httpx.Client, token: str | None, org_id: str, team_id: str,
                     user_id: str, role: str = "member") -> httpx.Response:
    headers = auth(token) if token else {}
    return client.post(team_url(org_id, team_id, "/members"),
                       json={"user_id": user_id, "role": role}, headers=headers)


def add_team_member(client: httpx.Client, token: str, org_id: str, team_id: str,
                    user_id: str, role: str = "member") -> dict:
    """Add a user to a team; return the 201 body {team_id, user, role}."""
    r = post_team_member(client, token, org_id, team_id, user_id, role)
    assert r.status_code == 201, f"add team member failed: {r.status_code} {r.text}"
    return r.json()


def remove_team_member(client: httpx.Client, token: str | None, org_id: str, team_id: str,
                       user_id: str) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.delete(team_url(org_id, team_id, f"/members/{user_id}"), headers=headers)


def list_teams(client: httpx.Client, token: str, org_id: str) -> list[dict]:
    """Every team of the org (all pages), in list order."""
    pages = walk_pages(client, team_url(org_id), headers=auth(token), limit=100)
    return [t for p in pages for t in p["items"]]


def list_team_members(client: httpx.Client, token: str, org_id: str, team_id: str) -> list[dict]:
    """Every {user, role} of a team (all pages), in list order."""
    pages = walk_pages(client, team_url(org_id, team_id, "/members"), headers=auth(token), limit=100)
    return [m for p in pages for m in p["items"]]


def team_member_roles(client: httpx.Client, token: str, org_id: str, team_id: str) -> dict:
    """{user_id: role} for a team."""
    return {m["user"]["id"]: m["role"] for m in list_team_members(client, token, org_id, team_id)}


def team_depths(teams: list[dict]) -> dict:
    """{team_id: level} (root = 1). Asserts every parent exists in the list and there is no cycle."""
    by_id = {t["id"]: t for t in teams}
    assert len(by_id) == len(teams), "duplicate team ids in list"
    depths: dict = {}
    for t in teams:
        seen = []
        cur = t
        while cur is not None:
            assert cur["id"] not in seen, f"cycle in team tree through {cur['id']}: {seen}"
            seen.append(cur["id"])
            p = cur["parent_team_id"]
            if p is None:
                cur = None
            else:
                assert p in by_id, f"team {cur['id']} has unknown parent {p}"
                cur = by_id[p]
        depths[t["id"]] = len(seen)
    return depths


def assert_tree_valid(teams: list[dict]) -> dict:
    """Acyclic, parents known, and nothing deeper than level 5. Returns {team_id: level}."""
    depths = team_depths(teams)
    too_deep = {k: v for k, v in depths.items() if v > MAX_TEAM_DEPTH}
    assert not too_deep, f"teams deeper than {MAX_TEAM_DEPTH}: {too_deep}"
    return depths


def org_event_ids(client: httpx.Client, token: str, org_id: str) -> list[str]:
    """Ids from GET /api/orgs/{o}/events (all pages), in list order."""
    pages = walk_pages(client, f"/api/orgs/{org_id}/events", headers=auth(token), limit=100)
    return [e["id"] for p in pages for e in p["items"]]


def org_order_ids(client: httpx.Client, token: str, org_id: str) -> list[str]:
    """Ids from GET /api/orgs/{o}/orders (all pages), in list order."""
    pages = walk_pages(client, f"/api/orgs/{org_id}/orders", headers=auth(token), limit=100)
    return [o["id"] for p in pages for o in p["items"]]


def staff_in_teams(client: httpx.Client, owner_token: str, org_id: str, *memberships,
                   user: tuple[dict, str] | None = None) -> tuple[dict, str]:
    """Add a (fresh or given) user to the org as staff, then to each (team, role) as the owner."""
    if user is None:
        user = register_user(client)
    add_member(client, owner_token, org_id, user[0]["email"], "staff")
    for team, role in memberships:
        add_team_member(client, owner_token, org_id, team["id"], user[0]["id"], role)
    return user


class TeamOrg:
    """An org with the tree

        Toronto > Music > Jazz
        Toronto > Sports
        Ottawa

    and staff users (all added by the owner):
        free        no team
        lead_tor    lead of Toronto
        lead_music  lead of Music
        mem_music   member of Music
        mem_jazz    member of Jazz
        mem_tor     member of Toronto
        lead_sports lead of Sports
        multi       member of Jazz and of Sports
    plus an outsider who owns org B (with its own team `b_team`).
    Each user attribute is a (user, token) pair.
    """

    STAFF = {
        "free": [],
        "lead_tor": [("tor", "lead")],
        "lead_music": [("music", "lead")],
        "mem_music": [("music", "member")],
        "mem_jazz": [("jazz", "member")],
        "mem_tor": [("tor", "member")],
        "lead_sports": [("sports", "lead")],
        "multi": [("jazz", "member"), ("sports", "member")],
    }

    def __init__(self, client: httpx.Client):
        self.owner, self.o_tok, self.org = owner_with_org(client)
        self.oid = self.org["id"]
        self.tor = create_team(client, self.o_tok, self.oid, "Toronto")
        self.music = create_team(client, self.o_tok, self.oid, "Music", self.tor["id"])
        self.jazz = create_team(client, self.o_tok, self.oid, "Jazz", self.music["id"])
        self.sports = create_team(client, self.o_tok, self.oid, "Sports", self.tor["id"])
        self.ottawa = create_team(client, self.o_tok, self.oid, "Ottawa")
        fresh = register_many(len(self.STAFF))
        for (name, memberships), user in zip(self.STAFF.items(), fresh):
            teams = [(getattr(self, t), role) for t, role in memberships]
            setattr(self, name, staff_in_teams(client, self.o_tok, self.oid, *teams, user=user))
        self.outsider, self.x_tok, self.org_b = owner_with_org(client)
        self.b_team = create_team(client, self.x_tok, self.org_b["id"], "B team")

    def tok(self, name: str) -> str:
        return getattr(self, name)[1]

    def uid(self, name: str) -> str:
        return getattr(self, name)[0]["id"]


# --------------------------------------------------------------------------
# P3: refunds, ledger, waitlist, event cancellation, check-in helpers
# --------------------------------------------------------------------------

REFUND_KEYS = {"id", "order_id", "amount_cents", "ticket_ids", "created_at"}           # DECISIONS 74
LEDGER_ENTRY_KEYS = {"id", "order_id", "event_id", "refund_id", "type", "amount_cents",
                     "created_at"}                                                     # DECISIONS 76
LEDGER_PAGE_KEYS = {"items", "next_cursor", "summary"}
SUMMARY_KEYS = {"gross_cents", "refunded_cents", "net_cents"}
SUMMARY_KEYS |= {"fees_cents", "tax_cents"}  # Addendum B (DECISIONS 89/90, 93)


def poll_until(fn, timeout: float = 10.0, interval: float = 0.2):
    """Call fn() -> (ok, value) until ok; return value. Raises with the last value on timeout."""
    deadline = time.monotonic() + timeout
    last = None
    while True:
        ok, last = fn()
        if ok:
            return last
        if time.monotonic() >= deadline:
            raise AssertionError(f"condition not reached within {timeout}s; last={last!r}")
        time.sleep(interval)


def psql_status(sql: str) -> tuple[int, str, str]:
    """Run SQL in the db container; return (returncode, stdout, stderr) without asserting."""
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "db", "psql", "-U", "gatehouse", "-d", "gatehouse",
         "-v", "ON_ERROR_STOP=1", "-At", "-c", sql],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
    )
    return r.returncode, r.stdout, r.stderr


def waitlist_count(tt_id: str) -> int:
    """Rows in waitlist_entries for one ticket type, from the DB."""
    return int(psql(f"SELECT count(*) FROM waitlist_entries WHERE ticket_type_id = {_uuid_lit(tt_id)}").strip())


def strip_me_order(item: dict) -> dict:
    """A GET /me/orders item without its `tickets` list, i.e. the plain order object.

    /me/orders items are order objects plus `tickets` (DECISIONS 111); stripping it lets
    older tests compare items with order objects. `tickets`, when present, must be a list.
    """
    assert isinstance(item, dict), f"/me/orders item must be an object: {item!r}"
    if "tickets" in item:
        assert isinstance(item["tickets"], list), f"/me/orders item tickets must be a list: {item!r}"
    return {k: v for k, v in item.items() if k != "tickets"}


def list_me_orders(client: httpx.Client, token: str, with_tickets: bool = False) -> list[dict]:
    """Every order from GET /api/me/orders (all pages), oldest first.

    By default each item is the plain order object (`tickets` stripped, see strip_me_order);
    with_tickets=True returns the raw items.
    """
    items = [o for p in walk_pages(client, "/api/me/orders", headers=auth(token), limit=100) for o in p["items"]]
    return items if with_tickets else [strip_me_order(o) for o in items]


def assert_me_order_shape(item, user_id: str | None = None) -> tuple[dict, list[dict]]:
    """Assert a /me/orders item (order object + `tickets`, DECISIONS 111); return (order, tickets).

    Tickets may lack `code` (held by someone else, DECISIONS 110); callers check which.
    """
    assert isinstance(item, dict) and set(item.keys()) == ME_ORDER_KEYS, (
        f"/me/orders item keys must be {ME_ORDER_KEYS}: {item!r}"
    )
    order = strip_me_order(item)
    assert_order_shape(order, user_id=user_id)
    for t in item["tickets"]:
        assert_ticket_shape(t, order_id=order["id"], code_hidden=None)
    return order, item["tickets"]


def list_me_tickets(client: httpx.Client, token: str) -> list[dict]:
    """Every ticket from GET /api/me/tickets (all pages), oldest first."""
    return [t for p in walk_pages(client, "/api/me/tickets", headers=auth(token), limit=100) for t in p["items"]]


# ---- refunds --------------------------------------------------------------

def refunds_url(org_id: str, order_id: str) -> str:
    return f"/api/orgs/{org_id}/orders/{order_id}/refunds"


def post_refund(client: httpx.Client, token: str | None, org_id: str, order_id: str,
                ticket_ids=None, key: str | None = "auto", body=None) -> httpx.Response:
    """POST .../refunds. key="auto" sends a fresh Idempotency-Key, None sends none.

    ticket_ids may hold ticket objects or id strings; body overrides the JSON body.
    """
    headers = auth(token) if token else {}
    if key == "auto":
        key = idem_key("r")
    if key is not None:
        headers["Idempotency-Key"] = key
    if body is None:
        ids = [t["id"] if isinstance(t, dict) else t for t in (ticket_ids or [])]
        body = {"ticket_ids": ids}
    return client.post(refunds_url(org_id, order_id), json=body, headers=headers)


def refund_tickets(client: httpx.Client, token: str, org_id: str, order_id: str, ticket_ids,
                   key: str | None = "auto") -> dict:
    """Refund and return the 201 body {refund, order}."""
    r = post_refund(client, token, org_id, order_id, ticket_ids, key=key)
    assert r.status_code == 201, f"refund failed: {r.status_code} {r.text}"
    return r.json()


def assert_refund_shape(refund, order_id: str | None = None, amount: int | None = None,
                        ticket_ids: list | None = None) -> None:
    assert isinstance(refund, dict) and set(refund.keys()) == REFUND_KEYS, (
        f"refund keys must be {REFUND_KEYS}: {refund!r}"
    )
    assert isinstance(refund["id"], str) and UUID4_RE.match(refund["id"]), refund
    assert_int(refund["amount_cents"], "amount_cents")
    assert refund["amount_cents"] >= 0, refund
    assert isinstance(refund["ticket_ids"], list) and refund["ticket_ids"], refund
    assert all(isinstance(x, str) for x in refund["ticket_ids"]), refund
    assert len(set(refund["ticket_ids"])) == len(refund["ticket_ids"]), refund
    assert_ts(refund["created_at"])
    if order_id is not None:
        assert refund["order_id"] == order_id, refund
    if amount is not None:
        assert refund["amount_cents"] == amount, refund
    if ticket_ids is not None:
        want = [t["id"] if isinstance(t, dict) else t for t in ticket_ids]
        assert refund["ticket_ids"] == want, (refund, want)


# ---- ledger ---------------------------------------------------------------

def ledger_url(org_id: str) -> str:
    return f"/api/orgs/{org_id}/ledger"


def get_ledger(client: httpx.Client, token: str | None, org_id: str, **params) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.get(ledger_url(org_id), params=params, headers=headers)


def assert_ledger_entry_shape(entry) -> None:
    assert isinstance(entry, dict) and set(entry.keys()) == LEDGER_ENTRY_KEYS, (
        f"ledger entry keys must be {LEDGER_ENTRY_KEYS}: {entry!r}"
    )
    assert isinstance(entry["id"], str) and UUID4_RE.match(entry["id"]), entry
    assert isinstance(entry["order_id"], str) and entry["order_id"], entry
    assert isinstance(entry["event_id"], str) and entry["event_id"], entry
    assert entry["type"] in ("payment", "refund"), entry
    assert_int(entry["amount_cents"], "amount_cents")
    assert entry["amount_cents"] >= 0, entry
    if entry["type"] == "payment":
        assert entry["refund_id"] is None, entry
    else:
        assert isinstance(entry["refund_id"], str) and UUID4_RE.match(entry["refund_id"]), entry
    assert_ts(entry["created_at"])


def assert_summary_shape(summary) -> None:
    assert isinstance(summary, dict) and set(summary.keys()) == SUMMARY_KEYS, (
        f"summary keys must be {SUMMARY_KEYS}: {summary!r}"
    )
    for k in SUMMARY_KEYS:
        assert_int(summary[k], k)
    assert summary["net_cents"] == summary["gross_cents"] - summary["refunded_cents"], summary


def assert_ledger_page(resp: httpx.Response) -> dict:
    """Assert a 200 ledger body {items, next_cursor, summary} and every entry's shape."""
    assert resp.status_code == 200, f"expected 200 ledger, got {resp.status_code}: {resp.text[:500]}"
    assert_json(resp)
    body = resp.json()
    assert isinstance(body, dict) and set(body.keys()) == LEDGER_PAGE_KEYS, f"bad ledger shape: {resp.text[:500]}"
    assert isinstance(body["items"], list), body
    nc = body["next_cursor"]
    assert nc is None or (isinstance(nc, str) and nc), f"bad next_cursor: {nc!r}"
    for e in body["items"]:
        assert_ledger_entry_shape(e)
    assert_summary_shape(body["summary"])
    return body


def walk_ledger(client: httpx.Client, token: str, org_id: str, limit: int | None = 100,
                max_pages: int = 1000) -> list[dict]:
    """Follow the ledger's next_cursor until null; return every page body."""
    pages, cursor = [], None
    for _ in range(max_pages):
        q = {}
        if limit is not None:
            q["limit"] = limit
        if cursor is not None:
            q["cursor"] = cursor
        body = assert_ledger_page(get_ledger(client, token, org_id, **q))
        pages.append(body)
        cursor = body["next_cursor"]
        if cursor is None:
            return pages
    raise AssertionError("ledger pagination did not terminate")


def ledger_all(client: httpx.Client, token: str, org_id: str, limit: int | None = 100) -> tuple[list[dict], dict]:
    """(every entry oldest first, summary). Asserts the summary is the same on every page."""
    pages = walk_ledger(client, token, org_id, limit=limit)
    summaries = [p["summary"] for p in pages]
    assert all(s == summaries[0] for s in summaries), f"summary changed between pages: {summaries}"
    return [e for p in pages for e in p["items"]], summaries[0]


def summary_of(entries: list[dict], fees_cents: int = 0, tax_cents: int = 0) -> dict:
    """The summary a list of ledger entries should produce.

    Fees and tax can't be derived from entries alone; pass them when the data has any
    (Addendum B, DECISIONS 93). They default to 0 for fee-free, tax-free data.
    """
    gross = sum(e["amount_cents"] for e in entries if e["type"] == "payment")
    refunded = sum(e["amount_cents"] for e in entries if e["type"] == "refund")
    return {"gross_cents": gross, "refunded_cents": refunded, "net_cents": gross - refunded,
            "fees_cents": fees_cents, "tax_cents": tax_cents}


def summary(gross: int, refunded: int, fees: int = 0, tax: int = 0) -> dict:
    """An expected ledger summary (net is derived). fees/tax default to 0."""
    return {"gross_cents": gross, "refunded_cents": refunded, "net_cents": gross - refunded,
            "fees_cents": fees, "tax_cents": tax}


# ---- event cancellation and check-in ---------------------------------------

def cancel_event(client: httpx.Client, token: str | None, org_id: str, event_id: str) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.post(f"/api/orgs/{org_id}/events/{event_id}/cancel", headers=headers)


def check_in(client: httpx.Client, token: str | None, org_id: str, event_id: str,
             code: str | None = None, body=None) -> httpx.Response:
    """POST .../check-in with {"code": code}, or the given body."""
    headers = auth(token) if token else {}
    payload = {"code": code} if body is None else body
    return client.post(f"/api/orgs/{org_id}/events/{event_id}/check-in", json=payload, headers=headers)


# ---- waitlist ---------------------------------------------------------------

def waitlist_url(event_id: str, tt_id: str, suffix: str = "") -> str:
    return f"/api/events/{event_id}/ticket-types/{tt_id}/waitlist{suffix}"


def join_waitlist(client: httpx.Client, token: str | None, event_id: str, tt_id: str) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.post(waitlist_url(event_id, tt_id), headers=headers)


def leave_waitlist(client: httpx.Client, token: str | None, event_id: str, tt_id: str) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.delete(waitlist_url(event_id, tt_id), headers=headers)


def waitlist_me(client: httpx.Client, token: str | None, event_id: str, tt_id: str) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.get(waitlist_url(event_id, tt_id, "/me"), headers=headers)


def assert_position(resp: httpx.Response, status: int = 200) -> int:
    """Assert a {position} body (exactly one integer key, >= 1) and return the position."""
    assert resp.status_code == status, f"expected {status} position, got {resp.status_code}: {resp.text[:500]}"
    assert_json(resp)
    body = resp.json()
    assert isinstance(body, dict) and set(body.keys()) == {"position"}, f"bad position body: {resp.text[:300]}"
    assert_int(body["position"], "position")
    assert body["position"] >= 1, body
    return body["position"]


def waitlist_position(client: httpx.Client, token: str, event_id: str, tt_id: str) -> int | None:
    """The caller's position, or None when /me is 404 not_found."""
    r = waitlist_me(client, token, event_id, tt_id)
    if r.status_code == 404:
        assert_error(r, 404, "not_found")
        return None
    return assert_position(r)


def join(client: httpx.Client, token: str, event_id: str, tt_id: str) -> int:
    """Join a waitlist (asserts 201) and return the position."""
    return assert_position(join_waitlist(client, token, event_id, tt_id), 201)


# ---- concurrency --------------------------------------------------------------

def _raise_nofile(want: int = 4096) -> None:
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft != resource.RLIM_INFINITY and soft < want:
            target = want if hard == resource.RLIM_INFINITY else min(want, hard)
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except Exception:
        pass


def fire_parallel(calls) -> list:
    """Run each fn(client) on its own warmed client, all released together by a barrier.

    Returns a list (same order) of httpx.Response or the raised exception.
    """
    _raise_nofile()
    clients = [new_client(timeout=90.0) for _ in calls]
    try:
        map_threads(lambda c: c.get("/api/health"), clients, workers=32)

        def run(c, fn):
            try:
                return fn(c)
            except Exception as exc:  # reported by assert_no_5xx
                return exc

        return run_parallel(run, list(zip(clients, calls)))
    finally:
        for c in clients:
            c.close()


def assert_no_5xx(results, label: str) -> None:
    errors = [r for r in results if not isinstance(r, httpx.Response)]
    assert not errors, f"{label}: {len(errors)} requests raised, e.g. {errors[0]!r}"
    bad = [r for r in results if r.status_code >= 500]
    assert not bad, f"{label}: {len(bad)} 5xx responses, e.g. {bad[0].status_code} {bad[0].text[:300]}"


# --------------------------------------------------------------------------
# Addendum B PB2: promo code helpers
# --------------------------------------------------------------------------

PROMO_KEYS = {                                                                   # DECISIONS 94
    "id", "event_id", "code", "discount_type", "discount_value", "max_redemptions",
    "redemptions", "ticket_type_ids", "starts_at", "ends_at", "active", "created_at",
}
PROMO_CODE_RE = re.compile(r"^[A-Z0-9-]{4,32}$")   # returned codes are upper case


def new_code(prefix: str = "P") -> str:
    """A fresh, valid, upper-case promo code (letters, digits, hyphen; 4-32 chars)."""
    return f"{prefix}-{unique_suffix(10).upper()}"


def promo_url(org_id: str, event_id: str, promo_id: str | None = None) -> str:
    base = f"/api/orgs/{org_id}/events/{event_id}/promo-codes"
    return f"{base}/{promo_id}" if promo_id else base


def post_promo(client: httpx.Client, token: str | None, org_id: str, event_id: str,
               body=None, **fields) -> httpx.Response:
    """POST .../promo-codes. Without `body`, sends a valid default body with `fields` merged in."""
    if body is None:
        body = {"code": new_code(), "discount_type": "percent", "discount_value": 10, **fields}
    headers = auth(token) if token else {}
    return client.post(promo_url(org_id, event_id), json=body, headers=headers)


def patch_promo(client: httpx.Client, token: str | None, org_id: str, event_id: str,
                promo_id: str, body) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.patch(promo_url(org_id, event_id, promo_id), json=body, headers=headers)


def assert_promo_shape(promo, event_id: str | None = None, code: str | None = None) -> dict:
    """Assert a promo code object (DECISIONS 94) and return it."""
    assert isinstance(promo, dict) and set(promo.keys()) == PROMO_KEYS, (
        f"promo keys must be {PROMO_KEYS}: {promo!r}"
    )
    assert isinstance(promo["id"], str) and UUID4_RE.match(promo["id"]), promo
    assert isinstance(promo["event_id"], str) and promo["event_id"], promo
    assert isinstance(promo["code"], str) and PROMO_CODE_RE.match(promo["code"]), promo
    assert promo["discount_type"] in ("percent", "amount"), promo
    assert_int(promo["discount_value"], "discount_value")
    assert promo["discount_value"] >= 1, promo
    if promo["discount_type"] == "percent":
        assert promo["discount_value"] <= 100, promo
    assert promo["max_redemptions"] is None or assert_int(promo["max_redemptions"], "max_redemptions") >= 1, promo
    assert_int(promo["redemptions"], "redemptions")
    assert promo["redemptions"] >= 0, promo
    if promo["max_redemptions"] is not None:
        assert promo["redemptions"] <= promo["max_redemptions"], f"redemptions above max: {promo!r}"
    tts = promo["ticket_type_ids"]
    assert isinstance(tts, list) and all(isinstance(x, str) for x in tts), promo
    assert len(set(tts)) == len(tts), promo
    starts = assert_ts(promo["starts_at"]) if promo["starts_at"] is not None else None
    ends = assert_ts(promo["ends_at"]) if promo["ends_at"] is not None else None
    if starts is not None and ends is not None:
        assert ends > starts, promo
    assert type(promo["active"]) is bool, promo
    assert_ts(promo["created_at"])
    if event_id is not None:
        assert promo["event_id"] == event_id, promo
    if code is not None:
        assert promo["code"] == code, promo
    return promo


def create_promo(client: httpx.Client, token: str, org_id: str, event_id: str, **fields) -> dict:
    """Create a promo code (default: percent 10, fresh code) and return it. Asserts 201."""
    r = post_promo(client, token, org_id, event_id, **fields)
    assert r.status_code == 201, f"create promo failed: {r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert isinstance(body, dict) and set(body.keys()) == {"promo_code"}, body
    return assert_promo_shape(body["promo_code"], event_id=event_id)


def list_promos(client: httpx.Client, token: str, org_id: str, event_id: str) -> list[dict]:
    """Every promo code of an event (all pages), oldest first; each shape-checked."""
    pages = walk_pages(client, promo_url(org_id, event_id), headers=auth(token), limit=100)
    return [assert_promo_shape(p, event_id=event_id) for page in pages for p in page["items"]]


def promo_by_id(client: httpx.Client, token: str, org_id: str, event_id: str, promo_id: str) -> dict:
    found = [p for p in list_promos(client, token, org_id, event_id) if p["id"] == promo_id]
    assert len(found) == 1, f"promo {promo_id} not listed exactly once: {found!r}"
    return found[0]


def redemptions(client: httpx.Client, token: str, org_id: str, event_id: str, promo_id: str) -> int:
    """The promo's current `redemptions`, read from the list route."""
    return promo_by_id(client, token, org_id, event_id, promo_id)["redemptions"]


def post_promo_order(client: httpx.Client, token: str | None, event_id: str, items,
                     code=..., key: str | bytes | None = "auto") -> httpx.Response:
    """POST /api/events/{id}/orders with `promo_code` (code=... omits the field, None sends null)."""
    body = {"items": items}
    if code is not ...:
        body["promo_code"] = code
    return post_order(client, token, event_id, items, key=key, body=body)


# --------------------------------------------------------------------------
# Addendum B PB3: ticket transfer helpers
# --------------------------------------------------------------------------

def ticket_url(ticket_id: str, suffix: str = "") -> str:
    return f"/api/tickets/{ticket_id}{suffix}"


def get_ticket(client: httpx.Client, token: str | None, ticket_id: str) -> httpx.Response:
    headers = auth(token) if token else {}
    return client.get(ticket_url(ticket_id), headers=headers)


def post_transfer(client: httpx.Client, token: str | None, ticket_id: str, to_email=...,
                  body=..., raw: bytes | None = None) -> httpx.Response:
    """POST /api/tickets/{id}/transfer.

    Sends {"to_email": to_email} by default; `body` replaces the JSON body; `raw` sends
    bytes as application/json; with neither to_email nor body nor raw, no body is sent.
    """
    headers = auth(token) if token else {}
    url = ticket_url(ticket_id, "/transfer")
    if raw is not None:
        headers["Content-Type"] = "application/json"
        return client.post(url, content=raw, headers=headers)
    if body is not ...:
        return client.post(url, json=body, headers=headers)
    if to_email is not ...:
        return client.post(url, json={"to_email": to_email}, headers=headers)
    return client.post(url, headers=headers)


def assert_ticket_body(resp: httpx.Response, status: int = 200, code_hidden: bool = False) -> dict:
    """Assert a `{ticket}` body (exactly one key), with a code unless code_hidden, and
    return the ticket."""
    assert resp.status_code == status, f"expected {status} {{ticket}}, got {resp.status_code}: {resp.text[:500]}"
    assert_json(resp)
    body = resp.json()
    assert isinstance(body, dict) and set(body.keys()) == {"ticket"}, f"bad ticket body: {resp.text[:500]}"
    assert_ticket_shape(body["ticket"], code_hidden=code_hidden)
    return body["ticket"]


def db_ticket_code(ticket_id: str) -> str:
    return psql(f"SELECT code FROM tickets WHERE id = {_uuid_lit(ticket_id)}").strip()


def transfer_ticket(client: httpx.Client, token: str, ticket_id: str, to_email: str) -> dict:
    """Transfer a ticket and return it as its new holder sees it.

    The response is 200 {ticket} WITHOUT `code`: the caller is now the previous holder
    (Addendum B "Who sees the code", DECISIONS 108). The returned dict adds the new code,
    read from the database, so callers can compare it with the new holder's views.
    """
    moved = assert_ticket_body(post_transfer(client, token, ticket_id, to_email), code_hidden=True)
    return {**moved, "code": db_ticket_code(ticket_id)}


def fetch_ticket(client: httpx.Client, token: str, ticket_id: str) -> dict:
    """GET /api/tickets/{id} as its holder (asserts 200 {ticket}) and return the ticket."""
    return assert_ticket_body(get_ticket(client, token, ticket_id))


def backdate_event_start(event_id: str) -> None:
    """Make an event already started by moving its UTC start into the past (DB only)."""
    out = psql(f"UPDATE events SET starts_at = now() - interval '1 minute' WHERE id = {_uuid_lit(event_id)}")
    assert "UPDATE 1" in out, out
