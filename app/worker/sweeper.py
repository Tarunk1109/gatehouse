"""Periodic database maintenance run by the worker loop."""
import logging

from app.core.db import engine, execute, is_retryable
from app.orders import service as orders

log = logging.getLogger("gatehouse.worker")


def tick() -> None:
    """Expire pending orders past expires_at (T4), one transaction per order.

    Due ids are read unlocked; each order is then locked with SKIP LOCKED and
    re-checked, so a concurrent pay, cancel or other sweeper always wins cleanly.
    """
    with engine.connect() as db:
        ids = orders.due_order_ids(db)
        db.rollback()
    for order_id in ids:
        try:
            with engine.begin() as db:
                orders.expire_due(db, order_id)
        except Exception as exc:  # noqa: BLE001 - one bad order must not stop the sweep
            if not is_retryable(exc):
                log.error("expire failed: %s", type(exc).__name__)


def cleanup() -> None:
    """Drop expired sessions and login failures well outside the rate-limit window."""
    with engine.begin() as db:
        execute(db, "DELETE FROM sessions WHERE expires_at <= now()")
        execute(db, "DELETE FROM login_failures WHERE created_at < now() - interval '1 hour'")
