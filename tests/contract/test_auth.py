"""Auth contract: A1-A8.

Note (A6): follows the literal spec ("more than 10 failed logins", CLAUDE.md
amendment, DECISIONS P-2): a login is blocked only when more than 10 failures for
the (trimmed, lowercased) email are already recorded in the last 60 s. After exactly
10 failures the right password still logs in and an 11th wrong one is 401; the next
attempt is 429 even with the right password.
Note (A1): an email without '@' is treated as invalid input (400); the spec
does not define email syntax, this is the most literal reading of "invalid input".
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from conftest import (
    DEFAULT_PASSWORD,
    assert_error,
    assert_json,
    assert_ts,
    assert_user_shape,
    auth,
    login,
    login_token,
    psql,
    register_user,
    sql_literal,
    unique_email,
    unique_suffix,
)


def _register(client, **body):
    return client.post("/api/auth/register", json=body)


# --------------------------------------------------------------------------
# A1
# --------------------------------------------------------------------------

def test_register(client):
    email = unique_email("reg")
    name = f"Reg {unique_suffix(6)}"
    r = _register(client, email=email, password=DEFAULT_PASSWORD, name=name)
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"user", "token"}, body
    assert_user_shape(body["user"], email=email, name=name)
    assert isinstance(body["token"], str) and body["token"]

    # The token works immediately.
    me = client.get("/api/me", headers=auth(body["token"]))
    assert me.status_code == 200, f"{me.status_code} {me.text}"
    assert me.json()["user"]["id"] == body["user"]["id"]


def test_register_email_normalized(client):
    local = f"Mixed.Case-{unique_suffix()}"
    raw = f"  {local}@Example.COM  "
    r = _register(client, email=raw, password=DEFAULT_PASSWORD, name="Norm")
    assert r.status_code == 201, f"{r.status_code} {r.text}"
    assert r.json()["user"]["email"] == f"{local}@example.com".lower()


def test_register_password_bounds(client):
    for length in (9, 1025):
        r = _register(client, email=unique_email("pw"), password="p" * length, name="Pw")
        assert_error(r, 400, "validation_error")
    for length in (10, 1024):
        email = unique_email("pw")
        pw = "p" * length
        r = _register(client, email=email, password=pw, name="Pw")
        assert r.status_code == 201, f"len {length}: {r.status_code} {r.text}"
        assert login(client, email, pw).status_code == 200


def test_register_validation(client):
    good = {"email": unique_email("val"), "password": DEFAULT_PASSWORD, "name": "Val"}

    # Missing each field.
    for missing in good:
        body = {k: v for k, v in good.items() if k != missing}
        assert_error(_register(client, **body), 400, "validation_error")

    # Unknown field.
    assert_error(_register(client, **good, role="owner"), 400, "validation_error")

    # Strict types.
    assert_error(_register(client, **{**good, "name": 123}), 400, "validation_error")
    assert_error(_register(client, **{**good, "email": 123}), 400, "validation_error")
    assert_error(_register(client, **{**good, "password": 12345678901}), 400, "validation_error")
    assert_error(_register(client, **{**good, "name": None}), 400, "validation_error")

    # NUL inside a JSON string.
    assert_error(_register(client, **{**good, "name": "bad\u0000name"}), 400, "validation_error")

    # Email syntax.
    assert_error(_register(client, **{**good, "email": "not-an-email"}), 400, "validation_error")

    # Malformed / wrong-shaped JSON bodies.
    for raw in (b"{not json", b"", b"[]", b'"string"', b"null", b"42"):
        r = client.post("/api/auth/register", content=raw,
                        headers={"Content-Type": "application/json"})
        assert_error(r, 400, "validation_error")

    # None of the above created the user.
    r = _register(client, **good)
    assert r.status_code == 201, f"{r.status_code} {r.text}"


def test_register_oversize_413(client):
    # DECISIONS (plan 5.22): JSON bodies over 1 MiB are 413.
    big = "x" * (1024 * 1024 + 10)
    r = _register(client, email=unique_email("big"), password=DEFAULT_PASSWORD, name=big)
    assert_error(r, 413, "payload_too_large")


def test_password_hashed_at_rest(client):
    email = unique_email("hash")
    password = f"Plain-{unique_suffix(16)}"
    register_user(client, email=email, password=password)
    row = psql(f"SELECT row_to_json(u)::text FROM users u WHERE email = {sql_literal(email)}")
    assert row.strip(), "user row not found"
    assert password not in row, "plaintext password stored"
    assert re.search(r"\$argon2(id|i|d)\$|\$2[aby]\$\d\d\$|scrypt", row), (
        "no slow-hash marker (argon2/bcrypt/scrypt) in user row"
    )


# --------------------------------------------------------------------------
# A2
# --------------------------------------------------------------------------

def test_email_taken_ci(client):
    local = f"taken-{unique_suffix()}"
    email = f"{local}@example.com"
    user, _ = register_user(client, email=email)

    for variant in (email, email.upper(), f"{local.upper()}@Example.Com", f"  {email}  "):
        r = _register(client, email=variant, password="another-password-1", name="Dup")
        assert_error(r, 409, "email_taken")

    # Login is case-insensitive too, and the original password still works.
    r = login(client, email.upper(), DEFAULT_PASSWORD)
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert r.json()["user"]["id"] == user["id"]


# --------------------------------------------------------------------------
# A3
# --------------------------------------------------------------------------

def test_login_uniform_failure(client):
    email = unique_email("uni")
    register_user(client, email=email)

    wrong_pw = login(client, email, "wrong-password-123")
    unknown = login(client, unique_email("ghost"), "wrong-password-123")

    m1 = assert_error(wrong_pw, 401, "unauthenticated")
    m2 = assert_error(unknown, 401, "unauthenticated")
    assert m1 == m2, f"messages differ: {m1!r} vs {m2!r}"
    assert wrong_pw.content == unknown.content, (
        f"bodies differ: {wrong_pw.content!r} vs {unknown.content!r}"
    )


def test_login_success_shape(client):
    email = unique_email("login")
    user, reg_token = register_user(client, email=email, name="Login User")
    r = login(client, email, DEFAULT_PASSWORD)
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"user", "token"}, body
    assert_user_shape(body["user"], email=email, name="Login User")
    assert body["user"] == user
    assert isinstance(body["token"], str) and body["token"]
    assert body["token"] != reg_token


def test_login_validation(client):
    assert_error(client.post("/api/auth/login", json={"email": unique_email()}), 400,
                 "validation_error")
    assert_error(client.post("/api/auth/login", json={"password": DEFAULT_PASSWORD}), 400,
                 "validation_error")
    assert_error(client.post("/api/auth/login",
                             json={"email": 1, "password": DEFAULT_PASSWORD}),
                 400, "validation_error")
    assert_error(client.post("/api/auth/login",
                             json={"email": unique_email(), "password": DEFAULT_PASSWORD,
                                   "extra": True}),
                 400, "validation_error")
    assert_error(client.post("/api/auth/login", content=b"{bad",
                             headers={"Content-Type": "application/json"}),
                 400, "validation_error")


# --------------------------------------------------------------------------
# A4
# --------------------------------------------------------------------------

def test_token_expiry_backdated(client):
    email = unique_email("exp")
    _, token = register_user(client, email=email)
    assert client.get("/api/me", headers=auth(token)).status_code == 200

    user_sel = f"(SELECT id FROM users WHERE email = {sql_literal(email)})"

    # Fresh session expires ~24 h from now.
    secs = psql(
        f"SELECT extract(epoch FROM (expires_at - now()))::bigint "
        f"FROM sessions WHERE user_id = {user_sel}"
    ).split()
    assert secs, "no session row for user"
    for s in secs:
        assert 24 * 3600 - 300 <= int(s) <= 24 * 3600 + 5, f"session ttl {s}s is not 24 h"

    out = psql(
        f"UPDATE sessions SET expires_at = now() - interval '1 second' "
        f"WHERE user_id = {user_sel}"
    )
    m = re.search(r"UPDATE (\d+)", out)
    assert m and int(m.group(1)) >= 1, f"backdate touched no rows: {out!r}"

    assert_error(client.get("/api/me", headers=auth(token)), 401, "unauthenticated")
    assert_error(client.post("/api/auth/logout", headers=auth(token)), 401, "unauthenticated")


# --------------------------------------------------------------------------
# A5
# --------------------------------------------------------------------------

def test_logout_revokes(client):
    email = unique_email("logout")
    _, token1 = register_user(client, email=email)
    token2 = login_token(client, email)

    r = client.post("/api/auth/logout", headers=auth(token1))
    assert r.status_code == 204, f"{r.status_code} {r.text}"
    assert r.content == b"", f"204 must have empty body: {r.content!r}"

    assert_error(client.get("/api/me", headers=auth(token1)), 401, "unauthenticated")
    assert_error(client.post("/api/auth/logout", headers=auth(token1)), 401, "unauthenticated")

    # Other session of the same user is unaffected.
    me = client.get("/api/me", headers=auth(token2))
    assert me.status_code == 200, f"{me.status_code} {me.text}"

    # Logging in again still works.
    assert login(client, email).status_code == 200


def test_logout_requires_auth(client):
    assert_error(client.post("/api/auth/logout"), 401, "unauthenticated")
    assert_error(client.post("/api/auth/logout", headers=auth("nope")), 401, "unauthenticated")


# --------------------------------------------------------------------------
# A6
# --------------------------------------------------------------------------

def test_login_rate_limit(client):
    email = unique_email("rl")
    register_user(client, email=email)

    for i in range(10):
        r = login(client, email, f"wrong-password-{i:03d}")
        assert_error(r, 401, "unauthenticated")

    # Exactly 10 failures is not "more than 10": the right password logs in,
    # and an 11th wrong password is still an ordinary 401.
    assert login(client, email).status_code == 200
    assert_error(login(client, email, "wrong-password-010"), 401, "unauthenticated")

    # 11 failures recorded: blocked even with the correct password.
    assert_error(login(client, email, DEFAULT_PASSWORD), 429, "rate_limited")
    # The key is the normalized email.
    assert_error(login(client, f"  {email.upper()} ", DEFAULT_PASSWORD), 429, "rate_limited")

    # A different email is unaffected.
    other = unique_email("rl-other")
    register_user(client, email=other)
    assert login(client, other).status_code == 200


def test_login_rate_limit_unknown_email(client):
    email = unique_email("rl-ghost")
    for i in range(11):
        assert_error(login(client, email, f"wrong-password-{i:03d}"), 401, "unauthenticated")
    assert_error(login(client, email, DEFAULT_PASSWORD), 429, "rate_limited")


# --------------------------------------------------------------------------
# A7
# --------------------------------------------------------------------------

def test_user_shape(client):
    email = unique_email("shape")
    password = f"Secret-{unique_suffix(16)}"
    reg = _register(client, email=email, password=password, name="Shape")
    assert reg.status_code == 201, f"{reg.status_code} {reg.text}"
    token = reg.json()["token"]
    lg = login(client, email, password)
    assert lg.status_code == 200, f"{lg.status_code} {lg.text}"
    me = client.get("/api/me", headers=auth(token))
    assert me.status_code == 200, f"{me.status_code} {me.text}"

    now = datetime.now(timezone.utc)
    for resp in (reg, lg, me):
        user = resp.json()["user"]
        assert_user_shape(user, email=email, name="Shape")
        for forbidden in ("password", "password_hash", "hash", "token"):
            assert forbidden not in user, f"user leaks {forbidden}: {user}"
        assert password not in resp.text, "response echoes the password"
        assert "$argon2" not in resp.text and "$2b$" not in resp.text, "response leaks a hash"
        created = assert_ts(user["created_at"])
        assert abs(created - now) < timedelta(minutes=10), f"created_at far from now: {created}"
    # The token never appears inside the user object.
    assert token not in str(me.json()["user"])


# --------------------------------------------------------------------------
# A8
# --------------------------------------------------------------------------

def test_me(client):
    email = unique_email("me")
    user, token = register_user(client, email=email, name="Me Myself")

    r = client.get("/api/me", headers=auth(token))
    assert r.status_code == 200, f"{r.status_code} {r.text}"
    assert_json(r)
    body = r.json()
    assert set(body.keys()) == {"user"}, body
    assert body["user"] == user
    assert_user_shape(body["user"], email=email, name="Me Myself")

    bad_headers = [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        # "Bearer " (trailing space) removed: httpx refuses to send it, and servers
        # strip trailing header whitespace, so it is identical to "Bearer" above.
        {"Authorization": "Bearer garbage"},
        {"Authorization": "Bearer " + "a" * 500},
        {"Authorization": "Bearer ' OR '1'='1"},
        {"Authorization": token},  # missing scheme
        {"Authorization": f"Basic {token}"},
        {"Authorization": f"Bearer {token}x"},
    ]
    for h in bad_headers:
        assert_error(client.get("/api/me", headers=h), 401, "unauthenticated")
