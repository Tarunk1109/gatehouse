"""Security checks on the auth surface (CLAUDE.md non-negotiable 7: error
messages never echo user input)."""

from __future__ import annotations

from conftest import (
    DEFAULT_PASSWORD,
    assert_error,
    login,
    register_user,
    unique_email,
    unique_suffix,
)


def test_errors_do_not_echo_input(client):
    marker = f"zq{unique_suffix(16)}"

    # Too-short password containing the marker.
    r = client.post("/api/auth/register",
                    json={"email": unique_email("echo"), "password": marker[:9], "name": "E"})
    assert_error(r, 400, "validation_error")
    assert marker[:9] not in r.text

    # Wrong-typed value with marker in an unknown field value.
    r = client.post("/api/auth/register",
                    json={"email": unique_email("echo"), "password": DEFAULT_PASSWORD,
                          "name": "E", "extra": marker})
    assert_error(r, 400, "validation_error")
    assert marker not in r.text

    # Invalid email containing the marker.
    r = client.post("/api/auth/register",
                    json={"email": marker, "password": DEFAULT_PASSWORD, "name": "E"})
    assert_error(r, 400, "validation_error")
    assert marker not in r.text

    # Failed login echoes neither the email nor the password.
    email = unique_email("echo")
    register_user(client, email=email)
    wrong = f"Wrong-{marker}"
    r = login(client, email, wrong)
    assert_error(r, 401, "unauthenticated")
    assert marker not in r.text and email not in r.text

    # Duplicate registration does not echo the password.
    pw = f"Dup-{marker}"
    r = client.post("/api/auth/register", json={"email": email, "password": pw, "name": "E"})
    assert_error(r, 409, "email_taken")
    assert marker not in r.text


def test_token_not_accepted_as_query_or_cookie(client):
    _, token = register_user(client)
    assert_error(client.get("/api/me", params={"token": token}), 401, "unauthenticated")
    assert_error(client.get("/api/me", headers={"Cookie": f"token={token}"}), 401,
                 "unauthenticated")
