"""Events, ticket types and event cancellation.

Lock order (CLAUDE.md rule 5): org (FOR SHARE, only when setting team_id), event,
then orders (id asc), tickets, ticket types. Event PATCH, publish and cancel
take the event exclusively (FOR NO KEY UPDATE); ticket type writes take it
FOR SHARE so they serialize against cancel and publish but not each other.
"""
from datetime import datetime

from sqlalchemy.engine import Connection

from app import serializers
from app.core.db import all_rows, execute, one, scalar
from app.core.errors import conflict, forbidden, not_found, validation
from app.core.timeutil import local_to_utc, parse_local, parse_utc, zone
from app.inventory import service as inventory
from app.orders import service as orders
from app.promos import service as promos
from app.refunds import service as refunds
from app.teams import service as teams
from app.waitlist import service as waitlist
from app.webhooks.outbox import emit

EVENT_FIELDS = ("title", "description", "timezone", "starts_at_local", "ends_at_local")
_TIME_FIELDS = frozenset({"timezone", "starts_at_local", "ends_at_local"})


# ---------------------------------------------------------------- loads

def reload_event(db: Connection, org_id, event_id) -> dict | None:
    """An event scoped by its org, with NO visibility check. Only for re-reading an
    event after visibility.load_event has authorized the caller (CLAUDE.md rule 13)."""
    return one(
        db,
        "SELECT e.id, e.seq, e.org_id, e.team_id, e.title, e.description, e.timezone,"
        " e.starts_at_local, e.ends_at_local, e.starts_at, e.ends_at, e.status, e.tax_rate_bps, e.created_at,"
        " EXISTS (SELECT 1 FROM event_covers c WHERE c.event_id = e.id) AS has_cover"
        " FROM events e WHERE e.id = :id AND e.org_id = :org",
        id=event_id, org=org_id,
    )


def load_public_event(db: Connection, event_id) -> dict | None:
    return one(
        db,
        "SELECT e.id, e.seq, e.org_id, e.team_id, e.title, e.description, e.timezone,"
        " e.starts_at_local, e.ends_at_local, e.starts_at, e.ends_at, e.status, e.tax_rate_bps, e.created_at,"
        " EXISTS (SELECT 1 FROM event_covers c WHERE c.event_id = e.id) AS has_cover"
        " FROM events e WHERE e.id = :id AND e.status = 'published'",
        id=event_id,
    )


def load_ticket_type(db: Connection, event_id, tt_id) -> dict | None:
    """A ticket type scoped by its event."""
    return one(
        db,
        "SELECT id, seq, event_id, org_id, name, price_cents, fee_cents, quantity, max_per_order,"
        " sales_start, sales_end, sold_count, held_count, seated, created_at"
        " FROM ticket_types WHERE id = :id AND event_id = :e",
        id=tt_id, e=event_id,
    )


def list_ticket_types(db: Connection, event_id) -> list[dict]:
    return all_rows(
        db,
        "SELECT id, seq, event_id, org_id, name, price_cents, fee_cents, quantity, max_per_order,"
        " sales_start, sales_end, sold_count, held_count, seated, created_at"
        " FROM ticket_types WHERE event_id = :e ORDER BY seq",
        e=event_id,
    )


def _lock_event(db: Connection, event_id, exclusive: bool) -> dict:
    if exclusive:
        row = one(db, "SELECT id, status FROM events WHERE id = :id FOR NO KEY UPDATE", id=event_id)
    else:
        row = one(db, "SELECT id, status FROM events WHERE id = :id FOR SHARE", id=event_id)
    if row is None:
        raise not_found()
    if row["status"] == "cancelled":
        raise conflict("event_cancelled")
    return row


# ---------------------------------------------------------------- times

def resolve_times(tz_name: str, start_local: str, end_local: str) -> tuple[datetime, datetime]:
    """Local wall-clock strings in tz -> (starts_at, ends_at) in UTC. 400 on any problem."""
    tz = zone(tz_name)
    starts_at = local_to_utc(parse_local(start_local, "starts_at_local"), tz)
    ends_at = local_to_utc(parse_local(end_local, "ends_at_local"), tz)
    if ends_at <= starts_at:
        raise validation("ends_at_local: must be after starts_at_local")
    return starts_at, ends_at


def merge_event(current: dict, fields: dict) -> dict:
    """Apply a PATCH to an event row; recompute UTC times if any time input changed."""
    merged = {f: fields.get(f, current[f]) for f in EVENT_FIELDS}
    if _TIME_FIELDS & fields.keys():
        merged["starts_at"], merged["ends_at"] = resolve_times(
            merged["timezone"], merged["starts_at_local"], merged["ends_at_local"]
        )
    else:
        merged["starts_at"], merged["ends_at"] = current["starts_at"], current["ends_at"]
    return merged


def parse_window(fields: dict) -> dict:
    """Parse sales_start/sales_end strings present in fields (None clears)."""
    out = {}
    for name in ("sales_start", "sales_end"):
        if name in fields:
            out[name] = parse_utc(fields[name], name) if fields[name] is not None else None
    return out


def check_window(sales_start, sales_end) -> None:
    if sales_start is not None and sales_end is not None and sales_end <= sales_start:
        raise validation("sales_end: must be after sales_start")


# ---------------------------------------------------------------- events

def create_event(db: Connection, org_id, actor_id, title: str, description: str, tz_name: str,
                 start_local: str, end_local: str, team_id=None, tax_rate_bps: int = 0) -> dict:
    """team_id was already checked by the route (404, 403); re-checked here under the org lock."""
    starts_at, ends_at = resolve_times(tz_name, start_local, end_local)
    if team_id is not None:
        access = teams.lock_team_ref(db, org_id, actor_id, team_id)
        if not access.covers_team(team_id):
            raise forbidden()
    row = one(
        db,
        "INSERT INTO events (org_id, team_id, title, description, timezone, starts_at_local,"
        " ends_at_local, starts_at, ends_at, tax_rate_bps)"
        " VALUES (:org, :team, :t, :d, :tz, :sl, :el, :sa, :ea, :bps)"
        " RETURNING id",
        org=org_id, team=team_id, t=title, d=description, tz=tz_name, sl=start_local,
        el=end_local, sa=starts_at, ea=ends_at, bps=tax_rate_bps,
    )
    return reload_event(db, org_id, row["id"])


def _id_str(value) -> str | None:
    return str(value) if value is not None else None


def can_move_team(access, current_team_id, new_team_id) -> bool:
    """Addendum A: the org owner, or a lead of both the current and the new team.
    Nobody leads a no-team event, and leads can't move an event to no team."""
    if access.is_owner:
        return True
    return new_team_id is not None and access.leads_team(current_team_id) \
        and access.leads_team(new_team_id)


def update_event(db: Connection, org_id, actor_id, event_id, fields: dict) -> dict:
    """fields may hold `team_id` (a uuid or None) that differs from the current value;
    the route already checked it (404, 403). Lock order: org (FOR SHARE), then event."""
    fields = dict(fields)
    access = None
    if "team_id" in fields:
        access = teams.lock_team_ref(db, org_id, actor_id, fields["team_id"])
    _lock_event(db, event_id, exclusive=True)
    if "team_id" in fields:
        new_team = fields.pop("team_id")
        current_team = scalar(db, "SELECT team_id FROM events WHERE id = :id", id=event_id)
        if _id_str(new_team) != _id_str(current_team):
            if not can_move_team(access, current_team, new_team):
                raise forbidden()
            execute(db, "UPDATE events SET team_id = :t WHERE id = :id", t=new_team, id=event_id)
    if "tax_rate_bps" in fields:
        # Existing orders keep the tax they were priced with (Addendum B).
        execute(db, "UPDATE events SET tax_rate_bps = :b WHERE id = :id",
                b=fields.pop("tax_rate_bps"), id=event_id)
    if fields:
        current = reload_event(db, org_id, event_id)
        merged = merge_event(current, fields)  # recomputed under the lock
        execute(
            db,
            "UPDATE events SET title = :t, description = :d, timezone = :tz,"
            " starts_at_local = :sl, ends_at_local = :el, starts_at = :sa, ends_at = :ea"
            " WHERE id = :id",
            t=merged["title"], d=merged["description"], tz=merged["timezone"],
            sl=merged["starts_at_local"], el=merged["ends_at_local"],
            sa=merged["starts_at"], ea=merged["ends_at"], id=event_id,
        )
    return reload_event(db, org_id, event_id)


def publish_event(db: Connection, org_id, event_id) -> dict:
    event = _lock_event(db, event_id, exclusive=True)
    if event["status"] == "draft":
        has_types = scalar(db, "SELECT EXISTS (SELECT 1 FROM ticket_types WHERE event_id = :e)",
                           e=event_id)
        if not has_types:
            raise conflict("no_ticket_types")
        execute(db, "UPDATE events SET status = 'published' WHERE id = :id", id=event_id)
    return reload_event(db, org_id, event_id)


# ---------------------------------------------------------------- cancel (T6)

def cancel_event(db: Connection, org_id, event_id) -> dict:
    """PLAN §4.2 T6, set-based, in one transaction under the exclusive event lock."""
    _lock_event(db, event_id, exclusive=True)  # 409 event_cancelled
    all_rows(
        db,
        "SELECT id FROM orders WHERE event_id = :e"
        " AND status IN ('pending', 'paid', 'partially_refunded') ORDER BY id FOR NO KEY UPDATE",
        e=event_id,
    )
    execute(db, "UPDATE events SET status = 'cancelled' WHERE id = :e", e=event_id)
    cancelled = all_rows(db, "UPDATE orders SET status = 'cancelled'"
                             " WHERE event_id = :e AND status = 'pending' RETURNING id", e=event_id)
    voided = all_rows(
        db,
        "UPDATE tickets SET status = 'void', refunded_cents = price_cents + fee_cents + tax_cents"
        " WHERE event_id = :e AND status <> 'void' RETURNING id, order_id, refunded_cents",
        e=event_id,
    )
    tt_ids = [r["id"] for r in all_rows(db, "SELECT id FROM ticket_types WHERE event_id = :e",
                                        e=event_id)]
    tts = inventory.lock_ticket_types(db, tt_ids)
    promos.release(db, [r["id"] for r in cancelled])  # after the ticket types (DECISIONS P-10)
    waitlist.clear_event(db, tt_ids)  # nobody is promoted from a cancelled event

    per_order: dict[str, list] = {}
    for t in voided:
        if t["order_id"] is not None:  # complimentary tickets are voided silently
            per_order.setdefault(str(t["order_id"]), []).append(t)
    refund_rows = []
    for order_id in sorted(per_order):
        tickets = per_order[order_id]
        if sum(t["refunded_cents"] for t in tickets) > 0:  # free orders: no refund, no entry
            order = {"id": order_id, "org_id": org_id}
            refund_rows.append(refunds.record_refund(db, order, [t["id"] for t in tickets],
                                                     "event_cancelled"))
    execute(db, "UPDATE orders SET status = 'refunded'"
                " WHERE event_id = :e AND status IN ('paid', 'partially_refunded')", e=event_id)
    inventory.clear(db, tts)

    order_ids = [r["order_id"] for r in refund_rows]
    items = orders.load_items(db, order_ids)
    for r in refund_rows:
        order = orders.load_order(db, r["order_id"])
        emit(db, org_id, "order.refunded",
             {"order": serializers.order(order, items[str(r["order_id"])]),
              "refund": serializers.refund(r)},
             event_id=event_id)
    event = reload_event(db, org_id, event_id)
    emit(db, org_id, "event.cancelled", {"event": serializers.event(event)}, event_id=event_id)
    return event


# ---------------------------------------------------------------- ticket types

def create_ticket_type(db: Connection, event: dict, name: str, price_cents: int, quantity: int | None,
                       max_per_order: int, window: dict, fee_cents: int = 0,
                       seats: list[str] | None = None) -> dict:
    _lock_event(db, event["id"], exclusive=False)
    row = one(
        db,
        "INSERT INTO ticket_types (event_id, org_id, name, price_cents, fee_cents, quantity,"
        " max_per_order, sales_start, sales_end, seated)"
        " VALUES (:e, :org, :n, :p, :f, :q, :m, :ss, :se, :seated)"
        " RETURNING id",
        e=event["id"], org=event["org_id"], n=name, p=price_cents, f=fee_cents,
        q=len(seats) if seats is not None else quantity, seated=seats is not None,
        m=max_per_order,
        ss=window.get("sales_start"), se=window.get("sales_end"),
    )
    if seats is not None:
        inventory.create_seats(db, row["id"], seats)
    return load_ticket_type(db, event["id"], row["id"])


def update_ticket_type(db: Connection, event_id, tt_id, fields: dict, window: dict) -> dict:
    _lock_event(db, event_id, exclusive=False)
    tt = inventory.lock_ticket_types(db, [tt_id]).get(str(tt_id))
    if tt is None:
        raise not_found()
    sales_start = window.get("sales_start", tt["sales_start"])
    sales_end = window.get("sales_end", tt["sales_end"])
    check_window(sales_start, sales_end)  # re-checked against the locked row
    tt["price_cents"] = fields.get("price_cents", tt["price_cents"])
    tt["fee_cents"] = fields.get("fee_cents", tt["fee_cents"])
    execute(
        db,
        "UPDATE ticket_types SET name = :n, price_cents = :p, fee_cents = :f, max_per_order = :m,"
        " sales_start = :ss, sales_end = :se WHERE id = :id",
        n=fields.get("name", tt["name"]), p=tt["price_cents"], f=tt["fee_cents"],
        m=fields.get("max_per_order", tt["max_per_order"]),
        ss=sales_start, se=sales_end, id=tt_id,
    )
    if "quantity" in fields:
        # After the price update, so a promotion triggered by a raise uses the new price.
        inventory.set_quantity(db, tt, fields["quantity"])
    return load_ticket_type(db, event_id, tt_id)
