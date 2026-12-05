"""The only code that reads-for-update or writes ticket type capacity counters.

Ticket type rows are the inventory mutex: callers lock them here, in id order,
after taking the event lock (CLAUDE.md rule 5). The DB CHECK
(sold_count + held_count <= quantity) is the backstop.
"""
from sqlalchemy.engine import Connection

from app.core.db import all_rows, execute
from app.core.errors import conflict


def lock_ticket_types(db: Connection, ids: list) -> dict:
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


def set_quantity(db: Connection, tt: dict, quantity: int) -> None:
    """Change capacity on a locked ticket type row. 409 if below sold + held."""
    if quantity < tt["sold_count"] + tt["held_count"]:
        raise conflict("quantity_below_sold")
    if quantity != tt["quantity"]:
        execute(db, "UPDATE ticket_types SET quantity = :q WHERE id = :id", q=quantity, id=tt["id"])
        tt["quantity"] = quantity
    # P3: raising quantity releases units to the waitlist via promote().
