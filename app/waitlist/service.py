"""Waitlist: join, leave, position, and the promotion step used by inventory.promote.

Every waitlist mutation runs under the ticket type lock (PLAN §4.2 T10), after
the event lock: event FOR SHARE > ticket type FOR NO KEY UPDATE > waitlist rows
> inserts. Position is 1 + entries that joined earlier, computed on read.
"""
from sqlalchemy.engine import Connection

from app import serializers
from app.core.db import execute, one, scalar
from app.core.errors import conflict, not_found
from app.inventory import service as inventory
from app.orders import pricing
from app.orders import service as orders
from app.webhooks.outbox import emit


# ---------------------------------------------------------------- reads

def position(db: Connection, tt_id, user_id) -> int | None:
    return scalar(
        db,
        "SELECT 1 + (SELECT count(*) FROM waitlist_entries o"
        "            WHERE o.ticket_type_id = w.ticket_type_id AND o.seq < w.seq)"
        " FROM waitlist_entries w WHERE w.ticket_type_id = :tt AND w.user_id = :u",
        tt=tt_id, u=user_id,
    )


def _lock_event(db: Connection, event_id) -> dict:
    """Event FOR SHARE; it must be published (else 404). Adds `started` (DB clock)."""
    event = one(
        db,
        "SELECT id, status, starts_at <= now() AS started FROM events WHERE id = :e FOR SHARE",
        e=event_id,
    )
    if event is None or event["status"] != "published":
        raise not_found()
    return event


def _lock_tt(db: Connection, tt_id) -> dict:
    tt = inventory.lock_ticket_types(db, [tt_id]).get(str(tt_id))
    if tt is None:
        raise not_found()
    return tt


# ---------------------------------------------------------------- T10 join / leave

def join(db: Connection, user_id, event_id, tt_id) -> int:
    """PLAN §4.6 order: (404s done by the route) > started > already on list > not sold out."""
    event = _lock_event(db, event_id)
    if event["started"]:
        raise conflict("sales_closed")
    tt = _lock_tt(db, tt_id)
    if position(db, tt["id"], user_id) is not None:
        raise conflict("already_on_waitlist")
    if inventory.remaining(tt) > 0:
        raise conflict("not_sold_out")
    row = one(
        db,
        "INSERT INTO waitlist_entries (ticket_type_id, user_id) VALUES (:tt, :u)"
        " ON CONFLICT DO NOTHING RETURNING seq",
        tt=tt["id"], u=user_id,
    )
    if row is None:
        raise conflict("already_on_waitlist")
    return position(db, tt["id"], user_id)


def leave(db: Connection, user_id, event_id, tt_id) -> None:
    _lock_event(db, event_id)
    tt = _lock_tt(db, tt_id)
    if execute(db, "DELETE FROM waitlist_entries WHERE ticket_type_id = :tt AND user_id = :u",
               tt=tt["id"], u=user_id) == 0:
        raise not_found()


def clear_event(db: Connection, tt_ids) -> None:
    """Event cancellation: drop every entry (caller holds the ticket type locks)."""
    execute(db, "DELETE FROM waitlist_entries WHERE ticket_type_id = ANY(CAST(:ids AS uuid[]))",
            ids=[str(i) for i in tt_ids])


# ---------------------------------------------------------------- promotion (inventory.promote)

def has_waiting(db: Connection, tt_id) -> bool:
    return bool(scalar(db, "SELECT EXISTS (SELECT 1 FROM waitlist_entries WHERE ticket_type_id = :tt)",
                       tt=tt_id))


def promotion_tax_rate(db: Connection, event_id) -> int | None:
    """The event's tax rate if promotion is open (published and not started), else None.
    The caller already holds the event lock."""
    return scalar(
        db,
        "SELECT tax_rate_bps FROM events WHERE id = :e AND status = 'published' AND starts_at > now()",
        e=event_id,
    )


def pop_first(db: Connection, tt_id):
    """Remove the first in line and return their user id (None if the list is empty)."""
    return scalar(
        db,
        "DELETE FROM waitlist_entries WHERE id = ("
        " SELECT id FROM waitlist_entries WHERE ticket_type_id = :tt ORDER BY seq LIMIT 1)"
        " RETURNING user_id",
        tt=tt_id,
    )


def create_promoted_order(db: Connection, tt: dict, user_id, unit: dict, free: bool) -> None:
    """A 1-ticket order for a promoted user, priced by inventory.promote (no promo code).
    inventory.promote already moved the counter."""
    sums = pricing.totals({str(tt["id"]): unit}, {str(tt["id"]): 1})
    row = orders.insert_order(db, user_id, tt["event_id"], tt["org_id"], sums, free,
                              source="waitlist")
    if tt["seated"]:
        seat = one(db, "SELECT label_key FROM seats WHERE ticket_type_id = :tt"
                   " AND state = 'available' ORDER BY seq LIMIT 1", tt=tt["id"])
        inventory.hold_seats(db, tt, [seat["label_key"]], row["id"], free)
    orders.insert_item(db, row["id"], tt["id"], 1, unit)
    order = orders.load_order(db, row["id"])
    items = orders.load_items(db, [order["id"]])[str(order["id"])]
    data = {"order": serializers.order(order, items)}
    if free:
        user = one(db, "SELECT email, name FROM users WHERE id = :u", u=user_id)
        orders.issue_tickets(db, order, items, user["email"], user["name"])
        emit(db, order["org_id"], "order.paid", data, event_id=order["event_id"])
    emit(db, order["org_id"], "waitlist.promoted", data, event_id=order["event_id"])
