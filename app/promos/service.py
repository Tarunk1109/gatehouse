"""Promo codes (Addendum B). The only writer of `promo_codes.redemptions` and
`promo_redemptions`.

Lock order (DECISIONS P-10): ... > ticket types (id asc) > seats > promo codes
(id asc) > waitlist > inserts. Order creation locks the promo row after its
ticket types; order release (cancel, expiry, event cancellation) gives the
redemption back after releasing its ticket types. Promo PATCH takes the event
FOR SHARE, then the promo row.

A code is usable when it is active and now (DB clock) is in [starts_at, ends_at).
Each order with a code is one redemption, counted when the order is created and
released only when a pending order expires or is cancelled (never by a refund).
"""
import re

from sqlalchemy.engine import Connection

from app.core.db import all_rows, execute, one, scalar
from app.core.errors import ApiError, conflict, not_found

CODE_RE = re.compile(r"\A[A-Za-z0-9-]{4,32}\Z")  # \Z: "$" would accept a trailing newline
COLUMNS = (
    "id, seq, org_id, event_id, code, discount_type, discount_value, max_redemptions,"
    " redemptions, ticket_type_ids, starts_at, ends_at, active, created_at"
)
_USABLE = ("active AND (starts_at IS NULL OR starts_at <= now())"
           " AND (ends_at IS NULL OR now() < ends_at)")


def invalid() -> ApiError:
    """Unknown, inactive, outside its window or not applicable: one message for all."""
    return ApiError(400, "invalid_promo_code", "The promo code is not valid for this order.")


# ---------------------------------------------------------------- organizer CRUD

def load(db: Connection, event_id, promo_id) -> dict | None:
    return one(db, f"SELECT {COLUMNS} FROM promo_codes WHERE id = :id AND event_id = :e",
               id=promo_id, e=event_id)


def _lock_open_event(db: Connection, event_id) -> None:
    status = scalar(db, "SELECT status FROM events WHERE id = :e FOR SHARE", e=event_id)
    if status is None:
        raise not_found()
    if status == "cancelled":
        raise conflict("event_cancelled")


def create(db: Connection, event: dict, fields: dict) -> dict:
    """fields are validated by the route (400s). 409 event_cancelled, promo_code_taken."""
    _lock_open_event(db, event["id"])
    row = one(
        db,
        "INSERT INTO promo_codes (org_id, event_id, code, discount_type, discount_value,"
        " max_redemptions, ticket_type_ids, starts_at, ends_at, active)"
        " VALUES (:org, :e, :code, :dt, :dv, :mr, CAST(:tts AS uuid[]), :sa, :ea, :act)"
        " ON CONFLICT (event_id, code) DO NOTHING RETURNING id",
        org=event["org_id"], e=event["id"], code=fields["code"], dt=fields["discount_type"],
        dv=fields["discount_value"], mr=fields["max_redemptions"], tts=fields["ticket_type_ids"],
        sa=fields["starts_at"], ea=fields["ends_at"], act=fields["active"],
    )
    if row is None:
        raise conflict("promo_code_taken")
    return load(db, event["id"], row["id"])


def update(db: Connection, event_id, promo_id, fields: dict) -> dict:
    """Only max_redemptions, ends_at, active (route checked shape and ends_at > starts_at)."""
    _lock_open_event(db, event_id)
    promo = one(db, f"SELECT {COLUMNS} FROM promo_codes WHERE id = :id AND event_id = :e"
                    " FOR NO KEY UPDATE", id=promo_id, e=event_id)
    if promo is None:
        raise not_found()
    if "max_redemptions" in fields and fields["max_redemptions"] is not None \
            and fields["max_redemptions"] < promo["redemptions"]:
        raise conflict("max_redemptions_below_used")
    merged = {k: fields.get(k, promo[k]) for k in ("max_redemptions", "ends_at", "active")}
    execute(
        db,
        "UPDATE promo_codes SET max_redemptions = :mr, ends_at = :ea, active = :act WHERE id = :id",
        mr=merged["max_redemptions"], ea=merged["ends_at"], act=merged["active"], id=promo_id,
    )
    return load(db, event_id, promo_id)


# ---------------------------------------------------------------- order time

def eligible(promo: dict, tt_id: str) -> bool:
    ids = promo["ticket_type_ids"]
    return not ids or tt_id in {str(i) for i in ids}


def find_usable(db: Connection, event_id, raw_code: str, tt_ids) -> dict:
    """Unlocked 400 phase: the code exists for this event, is usable now, and applies to
    at least one ticket type of the order. Else 400 invalid_promo_code."""
    if not CODE_RE.match(raw_code):
        raise invalid()
    promo = one(db, f"SELECT {COLUMNS}, {_USABLE} AS usable FROM promo_codes"
                    " WHERE event_id = :e AND code = :c", e=event_id, c=raw_code.upper())
    if promo is None or not promo["usable"] or not any(eligible(promo, t) for t in tt_ids):
        raise invalid()
    return promo


def claim(db: Connection, promo_id, user_id) -> dict:
    """Lock the promo row (after the ticket types) and re-check it. 400 if it stopped
    being usable meanwhile, then 409 promo_code_already_used, then promo_code_exhausted."""
    promo = one(db, f"SELECT {COLUMNS}, {_USABLE} AS usable FROM promo_codes WHERE id = :id"
                    " FOR NO KEY UPDATE", id=promo_id)
    if promo is None or not promo["usable"]:
        raise invalid()
    if scalar(db, "SELECT EXISTS (SELECT 1 FROM promo_redemptions"
                  " WHERE promo_code_id = :p AND user_id = :u AND active)", p=promo_id, u=user_id):
        raise conflict("promo_code_already_used")
    if promo["max_redemptions"] is not None and promo["redemptions"] >= promo["max_redemptions"]:
        raise conflict("promo_code_exhausted")
    return promo


def record(db: Connection, promo: dict, user_id, order_id) -> None:
    """After claim() and the order insert, in the same transaction."""
    execute(db, "INSERT INTO promo_redemptions (promo_code_id, user_id, order_id)"
                " VALUES (:p, :u, :o)", p=promo["id"], u=user_id, o=order_id)
    execute(db, "UPDATE promo_codes SET redemptions = redemptions + 1 WHERE id = :p", p=promo["id"])


def release(db: Connection, order_ids) -> None:
    """Pending orders that expired or were cancelled give their redemption back.
    Never called for refunds. Caller already holds the ticket type locks."""
    ids = [str(i) for i in order_ids]
    if not ids:
        return
    rows = all_rows(
        db,
        "UPDATE promo_redemptions SET active = false"
        " WHERE order_id = ANY(CAST(:ids AS uuid[])) AND active RETURNING promo_code_id",
        ids=ids,
    )
    counts: dict[str, int] = {}
    for r in rows:
        counts[str(r["promo_code_id"])] = counts.get(str(r["promo_code_id"]), 0) + 1
    for promo_id in sorted(counts):  # promo rows in id order
        execute(db, "UPDATE promo_codes SET redemptions = redemptions - :n WHERE id = :p",
                n=counts[promo_id], p=promo_id)
