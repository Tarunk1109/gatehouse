"""Check-in (PLAN §4.2 T7): event FOR SHARE, then one conditional UPDATE.

Two scanners with the same code: the second UPDATE waits on the row lock,
re-evaluates `status = 'valid'`, matches nothing, and is classified as
already_checked_in. Exactly one gets 200.
"""
from sqlalchemy.engine import Connection

from app import serializers
from app.core.db import one, scalar
from app.core.errors import conflict, not_found
from app.webhooks.outbox import emit

def check_in(db: Connection, event: dict, code: str) -> dict:
    one(db, "SELECT id FROM events WHERE id = :e FOR SHARE", e=event["id"])
    row = one(
        db,
        "UPDATE tickets SET status = 'checked_in', checked_in_at = now()"
        " WHERE code = :c AND event_id = :e AND status = 'valid'"
        " RETURNING id, seq, order_id, event_id, ticket_type_id, holder_email, holder_name,"
        " code, price_cents, status, checked_in_at, created_at",
        c=code, e=event["id"],
    )
    if row is None:
        status = scalar(db, "SELECT status FROM tickets WHERE code = :c AND event_id = :e",
                        c=code, e=event["id"])
        if status is None:
            raise not_found()  # unknown code, or a ticket of another event
        if status == "checked_in":
            raise conflict("already_checked_in")
        raise conflict("ticket_void")
    emit(db, event["org_id"], "ticket.checked_in", {"ticket": serializers.ticket_webhook(row)},
         event_id=event["id"])
    return row
