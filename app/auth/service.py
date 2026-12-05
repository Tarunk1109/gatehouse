"""Registration, login (with per-email rate limit), sessions."""
from sqlalchemy.engine import Connection

from app.core.db import execute, one, scalar
from app.core.errors import ApiError, conflict, unauthenticated
from app.core.security import new_token, token_hash, verify_password

SESSION_TTL = "24 hours"
LOGIN_WINDOW_SECONDS = 60
# Block only when MORE than this many failures are already recorded in the window
# (SPEC "more than 10"): after exactly 10, the right password still logs in and an
# 11th wrong one is 401; the 12th attempt is 429 (CLAUDE.md amendment, DECISIONS P-2).
LOGIN_MAX_FAILURES = 10


def create_user(db: Connection, email: str, name: str, password_hash: str) -> dict:
    row = one(
        db,
        "INSERT INTO users (email, name, password_hash) VALUES (:e, :n, :p)"
        " ON CONFLICT (email) DO NOTHING"
        " RETURNING id, email, name, created_at",
        e=email, n=name, p=password_hash,
    )
    if row is None:
        raise conflict("email_taken")
    return row


def create_session(db: Connection, user_id) -> str:
    token = new_token()
    execute(
        db,
        "INSERT INTO sessions (token_hash, user_id, expires_at)"
        " VALUES (:h, :u, now() + CAST(:ttl AS interval))",
        h=token_hash(token), u=user_id, ttl=SESSION_TTL,
    )
    return token


def is_rate_limited(db: Connection, email: str) -> bool:
    failures = scalar(
        db,
        "SELECT count(*) FROM login_failures"
        " WHERE email = :e AND created_at > now() - make_interval(secs => :w)",
        e=email, w=LOGIN_WINDOW_SECONDS,
    )
    return failures > LOGIN_MAX_FAILURES


def login(db: Connection, email: str, password: str) -> tuple[dict, str] | ApiError:
    """Return (user, token), or an ApiError to send after committing.

    Attempts for one normalized email (known or not) are serialized by a
    transaction-scoped advisory lock held through the count, the password check
    and the failure/session write, so concurrent guesses cannot all see fewer
    than LOGIN_MAX_FAILURES + 1 failures.
    """
    execute(db, "SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))", k="login:" + email)
    if is_rate_limited(db, email):
        raise ApiError(429, "rate_limited")
    row = one(db, "SELECT id, email, name, created_at, password_hash FROM users WHERE email = :e", e=email)
    # Always verify (against a dummy hash for unknown emails) so timing is uniform.
    if not verify_password(row["password_hash"] if row else None, password):
        execute(db, "INSERT INTO login_failures (email) VALUES (:e)", e=email)
        return unauthenticated_login()
    row.pop("password_hash")
    return row, create_session(db, row["id"])


def unauthenticated_login() -> ApiError:
    return ApiError(401, "unauthenticated", "Invalid email or password.")


def logout(db: Connection, digest: bytes) -> None:
    execute(db, "DELETE FROM sessions WHERE token_hash = :h", h=digest)


__all__ = ["create_session", "create_user", "login", "logout", "unauthenticated"]
