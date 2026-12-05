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
        "SELECT id, seq, event_id, org_id, name, price_cents, quantity, max_per_order,"
        " sales_start, sales_end, sold_count, held_count, created_at"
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


def reserve(db: Connection, tts: dict, lines: dict, paid: bool) -> None:
    """All-or-nothing: hold (pending order) or sell (free order) every line, or 409 sold_out."""
    for tt_id, qty in lines.items():
        if remaining(tts[tt_id]) < qty:
            raise conflict("sold_out")
    for tt_id in sorted(lines):
        qty = lines[tt_id]
        _add(db, tts[tt_id], held=0 if paid else qty, sold=qty if paid else 0)


def confirm(db: Connection, tts: dict, lines: dict) -> None:
    """A pending order was paid: its held units become sold."""
    for tt_id in sorted(lines):
        _add(db, tts[tt_id], held=-lines[tt_id], sold=lines[tt_id])


def release(db: Connection, tts: dict, lines: dict, sold: bool) -> None:
    """Give units back (held units of a pending order, or sold units), then promote."""
    for tt_id in sorted(lines):
        qty = lines[tt_id]
        _add(db, tts[tt_id], held=0 if sold else -qty, sold=-qty if sold else 0)
    promote(db, tts)


def promote(db: Connection, tts: dict) -> None:
    """Hand freed units to the waitlist, first in line first. Implemented in P3.

    Runs under the same ticket type locks as the release that freed the units,
    so `remaining` is never visibly above 0 while anyone is waiting.
    """
    return None


def set_quantity(db: Connection, tt: dict, quantity: int) -> None:
    """Change capacity on a locked ticket type row. 409 if below sold + held."""
    if quantity < tt["sold_count"] + tt["held_count"]:
        raise conflict("quantity_below_sold")
    if quantity != tt["quantity"]:
        execute(db, "UPDATE ticket_types SET quantity = :q WHERE id = :id", q=quantity, id=tt["id"])
        tt["quantity"] = quantity
    # P3: raising quantity releases units to the waitlist via promote().
