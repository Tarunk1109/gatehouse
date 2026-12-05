"""Periodic database maintenance run by the worker loop."""
from app.core.db import engine, execute


def tick() -> None:
    """Expire pending orders past expires_at. Implemented in P2."""
    return None


def cleanup() -> None:
    """Drop expired sessions and login failures well outside the rate-limit window."""
    with engine.begin() as db:
        execute(db, "DELETE FROM sessions WHERE expires_at <= now()")
        execute(db, "DELETE FROM login_failures WHERE created_at < now() - interval '1 hour'")
