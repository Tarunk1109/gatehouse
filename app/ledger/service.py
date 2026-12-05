"""The only writer of ledger_entries. Always called inside the business transaction.

The table is append-only (trigger) and the partial unique indexes make a second
payment entry for an order, or a second entry for a refund, impossible.
"""
from sqlalchemy.engine import Connection

from app.core.db import execute


def append(db: Connection, org_id, order_id, type_: str, amount_cents: int, refund_id=None) -> None:
    if type_ not in ("payment", "refund"):
        raise ValueError("ledger entry type must be payment or refund")
    execute(
        db,
        "INSERT INTO ledger_entries (org_id, order_id, refund_id, type, amount_cents)"
        " VALUES (:org, :o, :r, :t, :a)",
        org=org_id, o=order_id, r=refund_id, t=type_, a=amount_cents,
    )
