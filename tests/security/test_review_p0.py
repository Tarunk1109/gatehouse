"""Regression tests for the six reviewer findings against P0.

Black-box over HTTP (BASE_URL); the DB-credential test also reads
docker-compose.yml and runs non-disruptive `docker compose exec` commands.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import threading

from conftest import (
    DEFAULT_PASSWORD,
    REPO_ROOT,
    assert_error,
    assert_page,
    auth,
    create_org,
    docker_compose,
    new_client,
    register_user,
    unique_email,
    unique_slug,
    unique_suffix,
)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _b64url_nopad(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _concurrent_logins(email: str, password: str, n: int = 30) -> list:
    """Fire n logins at once (one client per thread, released by a barrier).

    Returns a list of (status_code, error_code_or_None, text).
    """
    gate = threading.Barrier(n)
    results: list = [None] * n
    clients = [new_client(timeout=120.0) for _ in range(n)]

    def worker(i: int) -> None:
        c = clients[i]
        try:
            gate.wait(timeout=60)
            r = c.post("/api/auth/login", json={"email": email, "password": password})
            code = None
            try:
                body = r.json()
                if isinstance(body, dict) and isinstance(body.get("error"), dict):
                    code = body["error"].get("code")
            except Exception:
                pass
            results[i] = (r.status_code, code, r.text[:200])
        except Exception as exc:  # surfaced in the assertion below
            results[i] = ("exc", type(exc).__name__, str(exc)[:200])

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)
    for c in clients:
        c.close()
    return results


def _assert_rate_limit_split(results: list, label: str) -> None:
    n401 = sum(1 for s, c, _ in results if s == 401 and c == "unauthenticated")
    n429 = sum(1 for s, c, _ in results if s == 429 and c == "rate_limited")
    summary: dict = {}
    for s, c, _ in results:
        summary[(s, c)] = summary.get((s, c), 0) + 1
    assert n401 == 10 and n429 == 20 and n401 + n429 == len(results), (
        f"[A6 / DECISIONS P-2] {label}: expected exactly 10x 401 unauthenticated and "
        f"20x 429 rate_limited from {len(results)} concurrent wrong logins, got {summary}"
    )


# --------------------------------------------------------------------------
# Finding 1: login rate limit under concurrency
# --------------------------------------------------------------------------

def test_login_rate_limit_concurrent():
    # Registered user: 30 concurrent wrong-password attempts.
    with new_client() as c:
        email = unique_email("rlc")
        register_user(c, email=email)

    results = _concurrent_logins(email, "Wrong-password-" + unique_suffix(8), 30)
    _assert_rate_limit_split(results, "registered email")

    # The right password is refused while the window is open.
    with new_client() as c:
        r = c.post("/api/auth/login", json={"email": email, "password": DEFAULT_PASSWORD})
        assert_error(r, 429, "rate_limited")

    # Unregistered email: same split.
    ghost = unique_email("rlc-ghost")
    results = _concurrent_logins(ghost, "Wrong-password-" + unique_suffix(8), 30)
    _assert_rate_limit_split(results, "unregistered email")


# --------------------------------------------------------------------------
# Finding 2: validation errors must not echo field names
# --------------------------------------------------------------------------

def test_validation_does_not_echo_field_names(client):
    marker = f"unexpected-secret-marker-{unique_suffix(24)}"
    body = {"email": unique_email("echo"), "password": DEFAULT_PASSWORD, "name": "Echo",
            marker: 1}
    r = client.post("/api/auth/register", json=body)
    assert_error(r, 400, "validation_error")
    assert marker not in r.text, f"register 400 echoes the unknown key name: {r.text[:500]}"
    hex_part = marker.rsplit("-", 1)[1]
    assert hex_part not in r.text, f"register 400 echoes part of the key name: {r.text[:500]}"

    # A 10,000-character key name must not be reflected (body stays small).
    long_key = "k" * 10_000
    body = {"email": unique_email("echo"), "password": DEFAULT_PASSWORD, "name": "Echo",
            long_key: 1}
    r = client.post("/api/auth/register", json=body)
    assert_error(r, 400, "validation_error")
    assert len(r.content) < 1000, (
        f"400 body is {len(r.content)} bytes for a 10,000-char key (reflected?): "
        f"{r.text[:300]}"
    )

    # Same for POST /api/orgs (authenticated).
    _, token = register_user(client)
    marker2 = f"unexpected-secret-marker-{unique_suffix(24)}"
    r = client.post("/api/orgs",
                    json={"name": "Echo org", "slug": unique_slug(), marker2: 1},
                    headers=auth(token))
    assert_error(r, 400, "validation_error")
    assert marker2 not in r.text, f"orgs 400 echoes the unknown key name: {r.text[:500]}"
    assert marker2.rsplit("-", 1)[1] not in r.text, r.text[:500]


# --------------------------------------------------------------------------
# Finding 3: fabricated cursors
# --------------------------------------------------------------------------

_B64URL = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def test_fabricated_cursor_rejected(client):
    _, token = register_user(client)
    orgs = [create_org(client, token) for _ in range(3)]
    h = auth(token)

    first = assert_page(client.get("/api/orgs", params={"limit": 1}, headers=h))
    assert len(first["items"]) == 1 and first["items"][0]["id"] == orgs[0]["id"], first
    real = first["next_cursor"]
    assert isinstance(real, str) and real, f"expected a next_cursor: {first}"

    second = assert_page(client.get("/api/orgs", params={"limit": 1, "cursor": real},
                                    headers=h))
    assert len(second["items"]) == 1 and second["items"][0]["id"] == orgs[1]["id"], second

    assert _b64url_nopad(json.dumps([123456789], separators=(",", ":")).encode()) == \
        "WzEyMzQ1Njc4OV0"

    fabricated: dict[str, str] = {}
    for val in ("[123456789]", "[1]", "[2]", "[9223372036854775807]",
                "[1180591620717411303424]"):
        fabricated[f"b64({val})"] = _b64url_nopad(val.encode())

    mid = len(real) // 2
    ch = real[mid]
    repl = next(x for x in _B64URL if x != ch and x != "=")
    fabricated["one char changed"] = real[:mid] + repl + real[mid + 1:]
    fabricated["char appended"] = real + ("A" if real[-1] != "A" else "B")
    fabricated["truncated by one"] = real[:-1]

    failures = []
    for label, cur in fabricated.items():
        r = client.get("/api/orgs", params={"limit": 1, "cursor": cur}, headers=h)
        ok = False
        if r.status_code == 400:
            try:
                assert_error(r, 400, "validation_error")
                ok = True
            except AssertionError:
                pass
        if not ok:
            failures.append(f"{label} ({cur!r}) -> {r.status_code} {r.text[:200]}")
    assert not failures, (
        "[R9] a cursor the server didn't issue must be 400 validation_error:\n  "
        + "\n  ".join(failures)
    )

    # The org-list cursor replayed on another list must never be a 500.
    r = client.get("/api/events", params={"org": orgs[0]["slug"], "cursor": real})
    assert r.status_code in (200, 400), (
        f"org cursor replayed on /api/events gave {r.status_code}: {r.text[:300]}"
    )
    if r.status_code == 400:
        assert_error(r, 400, "validation_error")
    else:
        assert_page(r)


# --------------------------------------------------------------------------
# Finding 4: zero-padded limits
# --------------------------------------------------------------------------

def test_limit_zero_padded(client):
    _, token = register_user(client)
    for _ in range(3):
        create_org(client, token)
    h = auth(token)

    for raw in ("0000000", "000"):
        r = client.get("/api/orgs", params={"limit": raw}, headers=h)
        assert_error(r, 400, "validation_error")

    page = assert_page(client.get("/api/orgs", params={"limit": "0000001"}, headers=h))
    assert len(page["items"]) == 1, f"limit=0000001 gave {len(page['items'])} items: {page}"
    assert page["next_cursor"] is not None, f"limit=0000001 must have a next_cursor: {page}"

    page = assert_page(client.get("/api/orgs", params={"limit": "0000002"}, headers=h))
    assert len(page["items"]) == 2, f"limit=0000002 gave {len(page['items'])} items: {page}"

    page = assert_page(client.get("/api/orgs", params={"limit": "00000000000000000003"},
                                  headers=h))
    assert len(page["items"]) == 3, (
        f"limit=00000000000000000003 gave {len(page['items'])} items: {page}"
    )


# --------------------------------------------------------------------------
# Finding 5: trailing slashes are 404, never a redirect
# --------------------------------------------------------------------------

def test_trailing_slash_no_redirect():
    with new_client(follow_redirects=False) as c:
        _, token = register_user(c)
        slug = unique_slug()
        cases = [
            ("GET /api/me/ (token)", c.get("/api/me/", headers=auth(token))),
            ("GET /api/me/ (no token)", c.get("/api/me/")),
            ("GET /api/health/", c.get("/api/health/")),
            ("POST /api/orgs/", c.post("/api/orgs/", json={"name": "Slash org", "slug": slug},
                                       headers=auth(token))),
            ("GET /api/events/", c.get("/api/events/")),
        ]
        failures = []
        for label, r in cases:
            if 300 <= r.status_code < 400 or "location" in r.headers:
                failures.append(f"{label}: {r.status_code} Location={r.headers.get('location')!r}")
                continue
            try:
                assert_error(r, 404, "not_found")
            except AssertionError as exc:
                failures.append(f"{label}: {exc}")
        assert not failures, "trailing-slash routes must be 404 not_found, no redirect:\n  " + \
            "\n  ".join(failures)

        # The POST to /api/orgs/ must not have created anything.
        r = c.get("/api/orgs", headers=auth(token))
        body = assert_page(r)
        assert all(o["slug"] != slug for o in body["items"]), (
            f"POST /api/orgs/ created an org: {body}"
        )


# --------------------------------------------------------------------------
# Finding 6: no hardcoded DB credentials
# --------------------------------------------------------------------------

_PW_KEY_RE = re.compile(
    r"^\s*-?\s*[\"']?(POSTGRES_PASSWORD|DB_PASSWORD)[\"']?\s*[:=]\s*(.*?)\s*$"
)
_PURE_REF_RE = re.compile(r"^[\"']?\$\{[A-Za-z_][A-Za-z0-9_]*\}[\"']?$")


def test_no_hardcoded_db_credentials():
    # (a) docker-compose.yml
    compose = (REPO_ROOT / "docker-compose.yml").read_text()
    assert "gatehouse-local-dev" not in compose, (
        "docker-compose.yml still contains the literal default DB password"
    )
    assert "POSTGRES_PASSWORD_FILE" in compose, (
        "docker-compose.yml does not use POSTGRES_PASSWORD_FILE"
    )
    bad = []
    for lineno, line in enumerate(compose.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        m = _PW_KEY_RE.match(line)
        if not m:
            continue
        value = m.group(2).split(" #", 1)[0].strip()
        # A key with no value or a pure ${VAR} reference (no default) carries no
        # literal; anything else (a literal, or ${VAR:-default}) is a hardcoded value.
        if value in ("", '""', "''") or _PURE_REF_RE.match(value):
            continue
        bad.append(f"line {lineno}: {m.group(1)} has a literal value")
    assert not bad, "docker-compose.yml hardcodes a DB password:\n  " + "\n  ".join(bad)

    # (b) no tracked file outside tests/ and harness/ contains the old literal
    # (harness/ keeps the reviewer's findings record, which quotes it).
    r = subprocess.run(
        ["git", "grep", "-n", "gatehouse-local-dev", "--", ".", ":(exclude)tests",
         ":(exclude)harness"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert r.returncode in (0, 1), f"git grep failed: {r.stderr[:300]}"
    hits = [ln.split(":", 2)[0] + ":" + ln.split(":", 2)[1] for ln in r.stdout.splitlines()]
    assert r.returncode == 1 and not hits, (
        f"tracked files outside tests/ and harness/ still contain the old DB password literal: {hits}"
    )

    # (c) the secret files exist in both containers with >= 32 bytes (contents never read).
    out = docker_compose(
        "exec", "-T", "db", "sh", "-c",
        'test -n "$POSTGRES_PASSWORD_FILE" && test -f "$POSTGRES_PASSWORD_FILE" '
        '&& wc -c < "$POSTGRES_PASSWORD_FILE"',
        timeout=60.0,
    )
    size = int(out.strip())
    assert size >= 32, f"db: $POSTGRES_PASSWORD_FILE is only {size} bytes"

    out = docker_compose(
        "exec", "-T", "app", "sh", "-c",
        'test -n "$DB_PASSWORD_FILE" && test -f "$DB_PASSWORD_FILE" '
        '&& wc -c < "$DB_PASSWORD_FILE"',
        timeout=60.0,
    )
    size = int(out.strip())
    assert size >= 32, f"app: $DB_PASSWORD_FILE is only {size} bytes"
