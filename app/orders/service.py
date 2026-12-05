"""Orders: create (T1), pay (T2), cancel (T3), expire (T4) and reads.

Lock order (CLAUDE.md rule 5, PLAN §4.2): idempotency key insert > event
FOR SHARE > order FOR NO KEY UPDATE > ticket types (id asc) > inserts. Every
state decision uses the database clock (`now()`), never Python's.

Functions that must commit before answering with an error (expire inline, then
409) return the ApiError instead of raising it; the route returns it as is.
"""
import json

from sqlalchemy.engine import Connection

from app import serializers
from app.core.db import all_rows, execute, one
from app.core.errors import ApiError, conflict, not_found, validation
from app.core.security import new_ticket_code, sha256_hex
from app.inventory import service as inventory
from app.ledger import service as ledger
from app.orders import pricing
from app.promos import service as promos
from app.settings import settings
from app.webhooks.outbox import emit

APPROVED_CARD = "4242424242424242"
DECLINED_CARD = "4000000000000002"

# Column lists shared by every SELECT that feeds serializers.order / serializers.ticket.
ORDER_COLUMNS = (
    "id, seq, user_id, event_id, org_id, subtotal_cents, discount_cents, fees_cents, tax_cents,"
    " total_cents, status, expires_at, paid_at, card_last4, promo_code, created_at"
)
TICKET_COLUMNS = (
    "id, seq, order_id, event_id, ticket_type_id, holder_email, holder_name, code,"
    " price_cents, fee_cents, tax_cents, refunded_cents, transfer_count, status, checked_in_at,"
    " seat_id, seat_label, created_at"
)


def prefixed(columns: str, alias: str) -> str:
    """ORDER_COLUMNS / TICKET_COLUMNS with a table alias, for joins."""
    return ", ".join(f"{alias}.{c.strip()}" for c in columns.split(","))


# ---------------------------------------------------------------- reads

def load_order(db: Connection, order_id) -> dict | None:
    """Unlocked, by id. Callers decide visibility (buyer or org member)."""
    return one(db, f"SELECT {ORDER_COLUMNS} FROM orders WHERE id = :id", id=order_id)


def load_items(db: Connection, order_ids: list) -> dict[str, list[dict]]:
    """{order_id_str: [items in ticket type creation order]} for a page of orders (no N+1)."""
    out: dict[str, list[dict]] = {str(i): [] for i in order_ids}
    if not order_ids:
        return out
    rows = all_rows(
        db,
        "SELECT oi.order_id, oi.ticket_type_id, oi.quantity, oi.unit_price_cents,"
        " oi.unit_discount_cents, oi.unit_fee_cents, oi.unit_tax_cents,"
        " CASE WHEN tt.seated THEN ARRAY(SELECT s.label FROM order_seats os"
        " JOIN seats s ON s.id = os.seat_id WHERE os.order_id = oi.order_id"
        " AND os.ticket_type_id = oi.ticket_type_id ORDER BY s.seq) END AS seats"
        " FROM order_items oi JOIN ticket_types tt ON tt.id = oi.ticket_type_id"
        " WHERE oi.order_id = ANY(CAST(:ids AS uuid[]))"
        " ORDER BY oi.order_id, tt.seq",
        ids=[str(i) for i in order_ids],
    )
    for r in rows:
        out[str(r["order_id"])].append(r)
    return out


def load_tickets(db: Connection, order_id) -> list[dict]:
    return all_rows(db, f"SELECT {TICKET_COLUMNS} FROM tickets WHERE order_id = :o ORDER BY seq",
                    o=order_id)


def detail(db: Connection, order: dict, viewer_email: str | None = None) -> dict:
    """viewer_email: set when the caller sees the order only as its buyer; tickets held by
    someone else then come without their code (Addendum B). None shows every code."""
    items = load_items(db, [order["id"]])[str(order["id"])]
    tickets = [serializers.ticket_for_viewer(t, viewer_email)
               for t in load_tickets(db, order["id"])]
    return {"order": serializers.order(order, items), "tickets": tickets}


def load_tickets_for(db: Connection, order_ids: list) -> dict[str, list[dict]]:
    """{order_id_str: [tickets in issue order]} for a page of orders (no N+1)."""
    out: dict[str, list[dict]] = {str(i): [] for i in order_ids}
    if not order_ids:
        return out
    rows = all_rows(db, f"SELECT {TICKET_COLUMNS} FROM tickets"
                        " WHERE order_id = ANY(CAST(:ids AS uuid[])) ORDER BY seq",
                    ids=[str(i) for i in order_ids])
    for r in rows:
        out[str(r["order_id"])].append(r)
    return out


# ---------------------------------------------------------------- shared steps

def _lines(items: list[dict]) -> dict[str, int]:
    return {str(i["ticket_type_id"]): int(i["quantity"]) for i in items}


def issue_tickets(db: Connection, order: dict, items: list[dict], holder_email: str,
                  holder_name: str) -> None:
    """One ticket per unit, prices copied from the order item (fixed when the order was
    created), codes of 192 random bits. price_cents is the price paid (after discount)."""
    for item in items:
        if item["seats"] is not None:
            execute(
                db,
                "INSERT INTO tickets (org_id, event_id, ticket_type_id, order_id, holder_email,"
                " holder_name, code, price_cents, fee_cents, tax_cents, seat_id, seat_label)"
                " SELECT :org, :e, :tt, :o, :em, :nm, u.code, :p, :fee, :tax, s.id, s.label"
                " FROM (SELECT seats.id, seats.label, row_number() OVER (ORDER BY seats.seq) AS n"
                " FROM order_seats os JOIN seats ON seats.id = os.seat_id"
                " WHERE os.order_id = :o AND os.ticket_type_id = :tt) s"
                " JOIN unnest(CAST(:codes AS text[])) WITH ORDINALITY AS u(code, n) ON u.n = s.n"
                " ORDER BY s.n",
                org=order["org_id"], e=order["event_id"], tt=item["ticket_type_id"], o=order["id"],
                em=holder_email, nm=holder_name,
                p=item["unit_price_cents"] - item["unit_discount_cents"],
                fee=item["unit_fee_cents"], tax=item["unit_tax_cents"],
                codes=[new_ticket_code() for _ in range(int(item["quantity"]))],
            )
            continue
        codes = [new_ticket_code() for _ in range(int(item["quantity"]))]
        execute(
            db,
            "INSERT INTO tickets (org_id, event_id, ticket_type_id, order_id, holder_email,"
            " holder_name, code, price_cents, fee_cents, tax_cents)"
            " SELECT :org, :e, :tt, :o, :em, :nm, u.c, :p, :fee, :tax"
            " FROM unnest(CAST(:codes AS text[])) WITH ORDINALITY AS u(c, n) ORDER BY u.n",
            org=order["org_id"], e=order["event_id"], tt=item["ticket_type_id"], o=order["id"],
            em=holder_email, nm=holder_name,
            p=item["unit_price_cents"] - item["unit_discount_cents"],
            fee=item["unit_fee_cents"], tax=item["unit_tax_cents"], codes=codes,
        )


def _lock_for_action(db: Connection, order_id) -> dict:
    """T2/T3 lock sequence: event FOR SHARE, then the order. Adds `overdue` (DB clock)."""
    current = load_order(db, order_id)
    if current is None:
        raise not_found()
    one(db, "SELECT id FROM events WHERE id = :e FOR SHARE", e=current["event_id"])
    order = one(
        db,
        f"SELECT {ORDER_COLUMNS},"
        " (expires_at IS NOT NULL AND expires_at <= now()) AS overdue"
        " FROM orders WHERE id = :id FOR NO KEY UPDATE",
        id=order_id,
    )
    if order is None:
        raise not_found()
    return order


def _end_pending(db: Connection, order: dict, status: str) -> dict:
    """Locked pending order -> expired or cancelled; its held units are released."""
    items = load_items(db, [order["id"]])[str(order["id"])]
    lines = _lines(items)
    tts = inventory.lock_ticket_types(db, lines.keys())
    if status == "expired":
        execute(db, "UPDATE orders SET status = 'expired' WHERE id = :id", id=order["id"])
    else:
        execute(db, "UPDATE orders SET status = 'cancelled' WHERE id = :id", id=order["id"])
    inventory.release(db, tts, lines, sold=False, order_id=order["id"])
    promos.release(db, [order["id"]])  # after the ticket types (DECISIONS P-10)
    return load_order(db, order["id"])


# ---------------------------------------------------------------- T1 create (and shared idempotency helpers)

def _fingerprint(event_id: str, lines: dict[str, int], promo_code: str | None, seats: dict) -> str:
    merged = ",".join(f"{tt}:S:{','.join(sorted(seats[tt]))}" if tt in seats else f"{tt}:{qty}"
                      for tt, qty in sorted(lines.items()))
    promo = f"|promo:{promo_code.upper()}" if promo_code is not None else ""
    return sha256_hex(f"order|{event_id}|{merged}{promo}")


def load_key(db: Connection, user_id, key: str) -> dict | None:
    """A committed idempotency key row (keys are per user, shared by every route)."""
    return one(
        db,
        "SELECT fingerprint, response_status, response_body FROM idempotency_keys"
        " WHERE user_id = :u AND key = :k",
        u=user_id, k=key,
    )


def claim_key(db: Connection, user_id, key: str, fingerprint: str) -> bool:
    """Insert the key row. A concurrent twin makes this wait, then return False."""
    return one(
        db,
        "INSERT INTO idempotency_keys (user_id, key, fingerprint) VALUES (:u, :k, :f)"
        " ON CONFLICT DO NOTHING RETURNING key",
        u=user_id, k=key, f=fingerprint,
    ) is not None


def store_response(db: Connection, user_id, key: str, status: int, body: dict) -> None:
    """Snapshot for replays; it commits with the action or not at all."""
    execute(
        db,
        "UPDATE idempotency_keys SET response_status = :s, response_body = CAST(:b AS jsonb)"
        " WHERE user_id = :u AND key = :k",
        s=status, b=json.dumps(body, separators=(",", ":")), u=user_id, k=key,
    )


def insert_order(db: Connection, user_id, event_id, org_id, sums: dict, free: bool, *,
                 key: str | None = None, source: str = "checkout", promo: dict | None = None) -> dict:
    """A free order is paid on the spot; otherwise pending with a hold of ORDER_HOLD_SECONDS."""
    return one(
        db,
        "INSERT INTO orders (user_id, event_id, org_id, subtotal_cents, discount_cents, fees_cents,"
        " tax_cents, total_cents, status, paid_at, expires_at, idempotency_key, source,"
        " promo_code_id, promo_code)"
        " VALUES (:u, :e, :org, :sub, :disc, :fees, :tax, :t,"
        " CASE WHEN :free THEN 'paid' ELSE 'pending' END,"
        " CASE WHEN :free THEN now() END,"
        " CASE WHEN :free THEN NULL"
        "      ELSE now() + make_interval(secs => CAST(:hold AS double precision)) END,"
        " :k, :src, :pid, :pcode) RETURNING id",
        u=user_id, e=event_id, org=org_id, sub=sums["subtotal_cents"],
        disc=sums["discount_cents"], fees=sums["fees_cents"], tax=sums["tax_cents"],
        t=sums["total_cents"], free=free, hold=settings.order_hold_seconds, k=key, src=source,
        pid=promo["id"] if promo else None, pcode=promo["code"] if promo else None,
    )


def insert_item(db: Connection, order_id, tt_id, quantity: int, u: dict) -> None:
    execute(
        db,
        "INSERT INTO order_items (order_id, ticket_type_id, quantity, unit_price_cents,"
        " unit_discount_cents, unit_fee_cents, unit_tax_cents)"
        " VALUES (:o, :tt, :q, :p, :d, :f, :x)",
        o=order_id, tt=tt_id, q=quantity, p=u["unit_price_cents"], d=u["unit_discount_cents"],
        f=u["unit_fee_cents"], x=u["unit_tax_cents"],
    )


def _on_sale(tt: dict, now) -> bool:
    if tt["sales_start"] is not None and now < tt["sales_start"]:
        return False
    if tt["sales_end"] is not None and now >= tt["sales_end"]:
        return False
    return True


def create_order(db: Connection, user: dict, event_id: str, key: str,
                 lines: dict[str, int], promo_code: str | None = None, seats: dict | None = None) -> tuple[int, dict]:
    """PLAN §4.2 T1 steps 3-12. Returns (status, body); a replay returns the stored pair."""
    # 3-4. Fingerprint (the promo code is part of the body), then look for a committed twin.
    seats = seats or {}
    fp = _fingerprint(event_id, lines, promo_code, seats)
    stored = load_key(db, user["id"], key)
    key_conflict = False
    if stored is not None:
        if stored["fingerprint"] == fp:
            return stored["response_status"], stored["response_body"]
        key_conflict = True

    # 5. Ticket types unlocked: membership in this event and max_per_order (400s).
    found = all_rows(
        db,
        "SELECT id, max_per_order, seated FROM ticket_types"
        " WHERE event_id = :e AND id = ANY(CAST(:ids AS uuid[]))",
        e=event_id, ids=sorted(lines),
    )
    if len(found) != len(lines):
        raise validation("items: ticket type does not belong to this event")
    for tt in found:
        tt_id = str(tt["id"])
        if tt["seated"] != (tt_id in seats):
            raise validation()
        if tt["seated"]:
            known = all_rows(db, "SELECT label_key FROM seats WHERE ticket_type_id = :tt"
                             " AND label_key = ANY(CAST(:keys AS text[]))", tt=tt_id, keys=seats[tt_id])
            if len(known) != len(seats[tt_id]):
                raise validation()
    for tt in found:
        if lines[str(tt["id"])] > tt["max_per_order"]:
            raise ApiError(400, "max_per_order_exceeded")

    # 5b. Promo code, unlocked: unknown, inactive, outside its window or not applicable (400).
    promo = promos.find_usable(db, event_id, promo_code, lines) if promo_code is not None else None

    # 6. Same key, different body.
    if key_conflict:
        raise conflict("idempotency_conflict")

    # 7. Claim the key. A concurrent twin makes this wait, then return no row.
    if not claim_key(db, user["id"], key, fp):
        stored = load_key(db, user["id"], key)
        if stored is not None and stored["fingerprint"] == fp:
            return stored["response_status"], stored["response_body"]
        raise conflict("idempotency_conflict")

    # 8. Event FOR SHARE: a concurrent cancel cannot slip past this order.
    event = one(
        db,
        "SELECT id, org_id, status, tax_rate_bps, starts_at <= now() AS started, now() AS db_now"
        " FROM events WHERE id = :id FOR SHARE",
        id=event_id,
    )
    if event is None or event["status"] != "published":
        raise not_found()

    # 9. Sales close at event start.
    if event["started"]:
        raise conflict("sales_closed")

    # 10. Lock ticket types in id order; max_per_order and per-line windows on the locked
    # rows (a concurrent edit may have changed them since step 5), then capacity.
    tts = inventory.lock_ticket_types(db, lines.keys())
    if any(lines[tt_id] > tts[tt_id]["max_per_order"] for tt_id in lines):
        raise ApiError(400, "max_per_order_exceeded")
    if any(not _on_sale(tts[tt_id], event["db_now"]) for tt_id in lines):
        raise conflict("sales_closed")
    units = {tt_id: pricing.unit(tts[tt_id]["price_cents"], tts[tt_id]["fee_cents"],
                                 event["tax_rate_bps"],
                                 promo if promo is not None and promos.eligible(promo, tt_id) else None)
             for tt_id in lines}
    sums = pricing.totals(units, lines)
    free = sums["total_cents"] == 0  # a price-0 ticket with a fee is not free
    inventory.reserve(db, tts, lines, paid=free, seats=seats)
    if promo is not None:
        promo = promos.claim(db, promo["id"], user["id"])  # locked after the ticket types

    # 11. Pending order with a hold, or a free order paid on the spot.
    row = insert_order(db, user["id"], event_id, event["org_id"], sums, free, key=key, promo=promo)
    for tt_id in sorted(seats):
        inventory.hold_seats(db, tts[tt_id], seats[tt_id], row["id"], free)
    if promo is not None:
        promos.record(db, promo, user["id"], row["id"])
    for tt_id in sorted(lines, key=lambda t: tts[t]["seq"]):
        insert_item(db, row["id"], tt_id, lines[tt_id], units[tt_id])
    order = load_order(db, row["id"])
    items = load_items(db, [order["id"]])[str(order["id"])]
    if free:
        issue_tickets(db, order, items, user["email"], user["name"])
        emit(db, order["org_id"], "order.paid", {"order": serializers.order(order, items)},
             event_id=order["event_id"])
    body = serializers.order_detail(order, items, load_tickets(db, order["id"]))

    # 12. Snapshot for replays; it commits with the order or not at all.
    store_response(db, user["id"], key, 201, body)
    return 201, body


# ---------------------------------------------------------------- T2 pay

def pay(db: Connection, user: dict, order_id, card_number: str) -> dict | ApiError:
    """Card value already validated (one of the two test cards)."""
    order = _lock_for_action(db, order_id)
    if order["status"] != "pending":
        raise conflict("invalid_order_state")
    if order["overdue"]:
        _end_pending(db, order, "expired")
        return conflict("invalid_order_state")  # returned: the expiry commits first
    if card_number == DECLINED_CARD:
        raise ApiError(402, "payment_declined")  # raised: nothing is written

    items = load_items(db, [order["id"]])[str(order["id"])]
    lines = _lines(items)
    tts = inventory.lock_ticket_types(db, lines.keys())
    inventory.confirm(db, tts, lines, order["id"])
    execute(
        db,
        "UPDATE orders SET status = 'paid', paid_at = now(), card_last4 = :l4 WHERE id = :id",
        l4=card_number[-4:], id=order["id"],
    )
    order = load_order(db, order["id"])
    issue_tickets(db, order, items, user["email"], user["name"])
    if order["total_cents"] > 0:
        ledger.append(db, order["org_id"], order["id"], "payment", order["total_cents"])
    emit(db, order["org_id"], "order.paid", {"order": serializers.order(order, items)},
             event_id=order["event_id"])
    return serializers.order_detail(order, items, load_tickets(db, order["id"]))


# ---------------------------------------------------------------- T3 cancel

def cancel(db: Connection, order_id) -> dict | ApiError:
    order = _lock_for_action(db, order_id)
    if order["status"] != "pending":
        raise conflict("invalid_order_state")
    if order["overdue"]:
        _end_pending(db, order, "expired")
        return conflict("invalid_order_state")
    order = _end_pending(db, order, "cancelled")
    items = load_items(db, [order["id"]])[str(order["id"])]
    return {"order": serializers.order(order, items)}


# ---------------------------------------------------------------- T4 expire

def due_order_ids(db: Connection, limit: int = 200) -> list:
    rows = all_rows(
        db,
        "SELECT id FROM orders WHERE status = 'pending' AND expires_at <= now()"
        " ORDER BY expires_at LIMIT :lim",
        lim=limit,
    )
    return [r["id"] for r in rows]


def expire_due(db: Connection, order_id) -> bool:
    """Sweeper step for one order. Skips anything locked; re-checks after locking."""
    current = load_order(db, order_id)
    if current is None:
        return False
    if one(db, "SELECT id FROM events WHERE id = :e FOR SHARE SKIP LOCKED",
           e=current["event_id"]) is None:
        return False
    order = one(
        db,
        "SELECT id, org_id, event_id, status,"
        " (expires_at IS NOT NULL AND expires_at <= now()) AS overdue"
        " FROM orders WHERE id = :id FOR NO KEY UPDATE SKIP LOCKED",
        id=order_id,
    )
    if order is None or order["status"] != "pending" or not order["overdue"]:
        return False
    _end_pending(db, order, "expired")
    return True
