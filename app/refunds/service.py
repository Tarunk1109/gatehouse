"""Refunds (PLAN §4.2 T5) and the shared void-and-refund step used by event cancellation.

Lock order (CLAUDE.md rule 5): idempotency key > event FOR SHARE > order >
tickets (id asc) > ticket types (id asc) > waitlist (via promote) > inserts.

Every voided ticket records `refunded_cents`, the amount paid back for it
(Addendum B): price paid + tax for a refund, price paid + fee + tax for an event
cancellation. A refund's `amount_cents` is the sum of its tickets'
`refunded_cents`, and that is what goes in the ledger. `fee_cents` / `tax_cents`
on the refund record the fee and tax parts paid back (ledger summary).
"""
from sqlalchemy.engine import Connection

from app import serializers
from app.core.db import all_rows, execute, one, scalar
from app.core.errors import conflict, not_found, validation
from app.core.security import sha256_hex
from app.inventory import service as inventory
from app.ledger import service as ledger
from app.orders import service as orders
from app.webhooks.outbox import emit

REFUNDABLE = ("paid", "partially_refunded")
NEVER_PAID = ("pending", "cancelled", "expired")


def _fingerprint(order_id, ticket_ids: list[str]) -> str:
    return sha256_hex(f"refund|{order_id}|{','.join(sorted(ticket_ids))}")


def record_refund(db: Connection, order: dict, ticket_ids: list, reason: str) -> dict:
    """Insert one refund for tickets just voided (refunded_cents set), point the tickets
    at it, and write its ledger entry. Returns the refund row."""
    row = one(
        db,
        "INSERT INTO refunds (org_id, order_id, amount_cents, fee_cents, tax_cents, ticket_ids,"
        " reason)"
        " SELECT :org, :o, coalesce(sum(t.refunded_cents), 0),"
        "        CASE WHEN :reason = 'event_cancelled' THEN coalesce(sum(t.fee_cents), 0) ELSE 0 END,"
        "        coalesce(sum(t.tax_cents), 0),"
        "        coalesce(array_agg(t.id ORDER BY t.seq), '{}'), :reason"
        " FROM tickets t WHERE t.id = ANY(CAST(:ids AS uuid[]))"
        " RETURNING id, order_id, amount_cents, ticket_ids, created_at",
        org=order["org_id"], o=order["id"], reason=reason, ids=[str(i) for i in ticket_ids],
    )
    execute(db, "UPDATE tickets SET refund_id = :r WHERE id = ANY(CAST(:ids AS uuid[]))",
            r=row["id"], ids=[str(i) for i in ticket_ids])
    ledger.append(db, order["org_id"], order["id"], "refund", row["amount_cents"], refund_id=row["id"])
    return row


def refund(db: Connection, user: dict, order_id, key: str, ticket_ids: list[str]) -> tuple[int, dict]:
    """The route already did 401/404/403 and the body/header 400s. Returns (status, body)."""
    # Replay of a committed success, before any 409 (PLAN §4.4).
    fp = _fingerprint(order_id, ticket_ids)
    stored = orders.load_key(db, user["id"], key)
    key_conflict = False
    if stored is not None:
        if stored["fingerprint"] == fp:
            return stored["response_status"], stored["response_body"]
        key_conflict = True

    # 400: every ticket belongs to this order (a ticket's order never changes).
    owned = scalar(
        db, "SELECT count(*) FROM tickets WHERE order_id = :o AND id = ANY(CAST(:ids AS uuid[]))",
        o=order_id, ids=ticket_ids,
    )
    if owned != len(ticket_ids):
        raise validation("ticket_ids: every ticket must belong to this order")
    if key_conflict:
        raise conflict("idempotency_conflict")
    if not orders.claim_key(db, user["id"], key, fp):
        stored = orders.load_key(db, user["id"], key)
        if stored is not None and stored["fingerprint"] == fp:
            return stored["response_status"], stored["response_body"]
        raise conflict("idempotency_conflict")

    # Locks: event, order, tickets, ticket types.
    event_id = scalar(db, "SELECT event_id FROM orders WHERE id = :o", o=order_id)
    one(db, "SELECT id FROM events WHERE id = :e FOR SHARE", e=event_id)
    order = one(db, "SELECT id, org_id, event_id, status FROM orders WHERE id = :o FOR NO KEY UPDATE",
                o=order_id)
    if order is None:
        raise not_found()
    # Never-paid orders are invalid_order_state; a (partially) refunded order reaches the
    # ticket checks, so refunding a void ticket again is already_refunded (DECISIONS 73).
    if order["status"] in NEVER_PAID:
        raise conflict("invalid_order_state")
    tickets = all_rows(
        db,
        "SELECT id, ticket_type_id, status FROM tickets WHERE id = ANY(CAST(:ids AS uuid[]))"
        " ORDER BY id FOR NO KEY UPDATE",
        ids=ticket_ids,
    )
    if any(t["status"] == "void" for t in tickets):
        raise conflict("already_refunded")
    if any(t["status"] == "checked_in" for t in tickets):
        raise conflict("ticket_checked_in")
    if order["status"] not in REFUNDABLE:
        raise conflict("invalid_order_state")
    lines: dict[str, int] = {}
    for t in tickets:
        lines[str(t["ticket_type_id"])] = lines.get(str(t["ticket_type_id"]), 0) + 1
    tts = inventory.lock_ticket_types(db, lines.keys())

    # Void, refund, ledger, release (which promotes), order status, webhook.
    # Fees are not refunded (Addendum B): price paid + tax.
    execute(db, "UPDATE tickets SET status = 'void', refunded_cents = price_cents + tax_cents"
                " WHERE id = ANY(CAST(:ids AS uuid[]))", ids=ticket_ids)
    refund_row = record_refund(db, order, ticket_ids, "refund")
    inventory.release(db, tts, lines, sold=True, ticket_ids=ticket_ids)
    live = scalar(db, "SELECT count(*) FROM tickets WHERE order_id = :o AND status <> 'void'",
                  o=order_id)
    execute(db, "UPDATE orders SET status = :s WHERE id = :o",
            s="partially_refunded" if live else "refunded", o=order_id)
    order = orders.load_order(db, order_id)
    items = orders.load_items(db, [order_id])[str(order_id)]
    body = {"refund": serializers.refund(refund_row), "order": serializers.order(order, items)}
    emit(db, order["org_id"], "order.refunded", body, event_id=order["event_id"])
    orders.store_response(db, user["id"], key, 201, body)
    return 201, body
