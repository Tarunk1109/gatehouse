"""The only code that reads-for-update or writes ticket type capacity counters.

Ticket type rows are the inventory mutex: callers lock them here, in id order,
after taking the event lock and any order lock (CLAUDE.md rule 5). The DB CHECK
(sold_count + held_count <= quantity) is the backstop.

Every function that changes counters takes the locked rows returned by
lock_ticket_types() and keeps them in step with the database, so callers can
read `remaining()` from them afterwards. `lines` is {ticket_type_id_str: qty}.
"""
from sqlalchemy.engine import Connection

from app.core.db import all_rows, execute
from app.core.errors import conflict


def lock_ticket_types(db: Connection, ids) -> dict:
    """Lock ticket type rows in id order. Returns {id_str: row}."""
    ordered = sorted({str(i) for i in ids})
    rows = all_rows(
        db,
        "SELECT id, seq, event_id, org_id, name, price_cents, fee_cents, quantity, max_per_order,"
        " sales_start, sales_end, sold_count, held_count, seated, created_at"
        " FROM ticket_types WHERE id = ANY(CAST(:ids AS uuid[]))"
        " ORDER BY id FOR NO KEY UPDATE",
        ids=ordered,
    )
    return {str(r["id"]): r for r in rows}


def remaining(tt: dict) -> int:
    return tt["quantity"] - tt["sold_count"] - tt["held_count"]


def _add(db: Connection, tt: dict, held: int, sold: int) -> None:
    execute(
        db,
        "UPDATE ticket_types SET held_count = held_count + :h, sold_count = sold_count + :s"
        " WHERE id = :id",
        h=held, s=sold, id=tt["id"],
    )
    tt["held_count"] += held
    tt["sold_count"] += sold


def reserve(db: Connection, tts: dict, lines: dict, paid: bool, seats: dict | None = None) -> None:
    """All-or-nothing: hold (pending order) or sell (free order) every line, or 409 sold_out."""
    for tt_id, qty in lines.items():
        if not tts[tt_id]["seated"] and remaining(tts[tt_id]) < qty:
            raise conflict("sold_out")
    for tt_id, keys in (seats or {}).items():
        rows = all_rows(db, "SELECT id FROM seats WHERE ticket_type_id = :tt"
                        " AND label_key = ANY(CAST(:keys AS text[])) AND state = 'available'",
                        tt=tt_id, keys=keys)
        if len(rows) != len(keys):
            raise conflict("seat_unavailable")
    for tt_id in sorted(lines):
        qty = lines[tt_id]
        _add(db, tts[tt_id], held=0 if paid else qty, sold=qty if paid else 0)


def confirm(db: Connection, tts: dict, lines: dict, order_id) -> None:
    """A pending order was paid: its held units become sold."""
    execute(db, "UPDATE seats SET state = 'sold' WHERE order_id = :o AND state = 'held'", o=order_id)
    for tt_id in sorted(lines):
        _add(db, tts[tt_id], held=-lines[tt_id], sold=lines[tt_id])


def release(db: Connection, tts: dict, lines: dict, sold: bool, *, order_id=None, ticket_ids=None) -> None:
    """Give units back (held units of a pending order, or sold units), then promote."""
    if sold:
        execute(db, "UPDATE seats SET state = 'available', order_id = NULL"
                " WHERE id IN (SELECT seat_id FROM tickets WHERE id = ANY(CAST(:ids AS uuid[])))",
                ids=ticket_ids or [])
    else:
        execute(db, "UPDATE seats SET state = 'available', order_id = NULL WHERE order_id = :o",
                o=order_id)
    for tt_id in sorted(lines):
        qty = lines[tt_id]
        _add(db, tts[tt_id], held=0 if sold else -qty, sold=-qty if sold else 0)
    promote(db, tts)


def promote(db: Connection, tts: dict) -> None:
    """Hand freed units to the waitlist, first in line first, one unit per person.

    Runs under the same ticket type locks as the release that freed the units,
    so `remaining` is never visibly above 0 while anyone is waiting. Nobody is
    promoted once the event has started or if it is not published.
    """
    from app.orders import pricing
    from app.waitlist import service as waitlist  # lazy: waitlist -> orders -> inventory

    for tt_id in sorted(tts):
        tt = tts[tt_id]
        if remaining(tt) <= 0 or not waitlist.has_waiting(db, tt["id"]):
            continue
        tax_rate_bps = waitlist.promotion_tax_rate(db, tt["event_id"])
        if tax_rate_bps is None:
            continue  # not published, or already started
        # Current price, fee and tax, never a promo code (Addendum B). Free only at total 0.
        unit = pricing.unit(tt["price_cents"], tt["fee_cents"], tax_rate_bps)
        free = pricing.unit_total(unit) == 0
        while remaining(tt) > 0:
            user_id = waitlist.pop_first(db, tt["id"])
            if user_id is None:
                break
            _add(db, tt, held=0 if free else 1, sold=1 if free else 0)
            waitlist.create_promoted_order(db, tt, user_id, unit, free)


def clear(db: Connection, tts: dict) -> None:
    """Event cancellation: every ticket is void and every pending order cancelled."""
    if not tts:
        return
    execute(
        db,
        "UPDATE ticket_types SET sold_count = 0, held_count = 0 WHERE id = ANY(CAST(:ids AS uuid[]))",
        ids=sorted(tts),
    )
    execute(db, "UPDATE seats SET state = 'available', order_id = NULL"
            " WHERE ticket_type_id = ANY(CAST(:ids AS uuid[]))", ids=sorted(tts))
    for tt in tts.values():
        tt["sold_count"] = 0
        tt["held_count"] = 0


def set_quantity(db: Connection, tt: dict, quantity: int) -> None:
    """Change capacity on a locked ticket type row. 409 if below sold + held."""
    if quantity < tt["sold_count"] + tt["held_count"]:
        raise conflict("quantity_below_sold")
    raised = quantity > tt["quantity"]
    if quantity != tt["quantity"]:
        execute(db, "UPDATE ticket_types SET quantity = :q WHERE id = :id", q=quantity, id=tt["id"])
        tt["quantity"] = quantity
    if raised:
        promote(db, {str(tt["id"]): tt})  # new units go to the waitlist first


def create_seats(db: Connection, tt_id, labels: list[str]) -> None:
    """Create the immutable labels in caller order, in the type's creation transaction."""
    execute(db, "INSERT INTO seats (ticket_type_id, label, label_key)"
            " SELECT :tt, u.label, upper(u.label)"
            " FROM unnest(CAST(:labels AS text[])) WITH ORDINALITY AS u(label, n) ORDER BY u.n",
            tt=tt_id, labels=labels)


def hold_seats(db: Connection, tt: dict, keys: list[str], order_id, sold: bool) -> None:
    """Caller holds this type's inventory mutex. Roll back the entire order on contention."""
    rows = all_rows(db, "UPDATE seats SET state = :state, order_id = :o"
                    " WHERE ticket_type_id = :tt AND label_key = ANY(CAST(:keys AS text[]))"
                    " AND state = 'available' RETURNING id",
                    state="sold" if sold else "held", o=order_id, tt=tt["id"], keys=keys)
    if len(rows) != len(keys):
        raise conflict("seat_unavailable")
    execute(db, "INSERT INTO order_seats (order_id, seat_id, ticket_type_id)"
            " SELECT :o, id, ticket_type_id FROM seats"
            " WHERE id = ANY(CAST(:ids AS uuid[]))", o=order_id, ids=[str(r["id"]) for r in rows])
