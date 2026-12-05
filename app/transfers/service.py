"""Ticket transfers (Addendum B).

Lock order (DECISIONS P-10): event FOR SHARE > the ticket FOR NO KEY UPDATE.
This matches refunds (event > order > tickets) and check-in (event > one
conditional UPDATE on the ticket), so the races resolve on the ticket row lock:
- vs check-in with the old code: check-in's `WHERE code = :old AND status = 'valid'`
  is re-evaluated after the transfer commits, matches nothing, and is a 404;
  if check-in commits first the transfer sees `checked_in` (409).
- vs refund: if the refund commits first the transfer sees `void` (409);
  otherwise the refund voids the transferred ticket.
- vs another transfer: the loser re-reads the row, is no longer the holder: 404.
"""
from sqlalchemy.engine import Connection

from app import serializers
from app.core.db import one
from app.core.errors import conflict, not_found
from app.core.security import new_ticket_code
from app.orders.service import TICKET_COLUMNS
from app.webhooks.outbox import emit

MAX_TRANSFERS = 3


def load_held(db: Connection, ticket_id, email: str) -> dict | None:
    """A ticket whose current holder is `email` (stored lowercased), else None."""
    return one(db, f"SELECT {TICKET_COLUMNS} FROM tickets WHERE id = :id AND holder_email = :em",
               id=ticket_id, em=email)


def transfer(db: Connection, user: dict, ticket: dict, to_email: str) -> dict:
    """The route already checked the holder (404) and the body (400)."""
    event = one(
        db,
        "SELECT id, org_id, status = 'published' AND starts_at > now() AS open"
        " FROM events WHERE id = :e FOR SHARE",
        e=ticket["event_id"],
    )
    row = one(db, f"SELECT {TICKET_COLUMNS} FROM tickets WHERE id = :id FOR NO KEY UPDATE",
              id=ticket["id"])
    if row is None or row["holder_email"] != user["email"]:
        raise not_found()  # someone else's transfer won: the caller is no longer the holder
    if row["status"] == "void":
        raise conflict("ticket_void")
    if row["status"] == "checked_in":
        raise conflict("ticket_checked_in")
    if not event["open"]:
        raise conflict("transfer_closed")
    if row["transfer_count"] >= MAX_TRANSFERS:
        raise conflict("transfer_limit_reached")
    # holder_name is cleared, never looked up: a name taken from `users` would tell the
    # sender whether `to_email` has an account (DECISIONS 108).
    updated = one(
        db,
        "UPDATE tickets SET holder_email = :em, holder_name = NULL, code = :code,"
        " transfer_count = transfer_count + 1 WHERE id = :id"
        f" RETURNING {TICKET_COLUMNS}",
        em=to_email, code=new_ticket_code(), id=row["id"],
    )
    emit(db, event["org_id"], "ticket.transferred",
         {"ticket": serializers.ticket_webhook(updated), "from_email": row["holder_email"],
          "to_email": to_email},
         event_id=event["id"])
    return updated
