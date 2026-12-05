"""Orders, payments and order reads.

Pipeline: auth (401) > event or order lookup (404) > role / buyer check (403) >
body and Idempotency-Key (413, 400) > service (409, 402 last).

Order visibility: the buyer (teams never matter, Addendum A rule 9), or a member
of the event's org who covers the event (visibility.covers_event). Everyone
else gets 404. A member who can see it but is not the buyer gets 403 on pay and
cancel.
"""
import uuid
import re

from app import serializers
from app.core import authz, visibility
from app.core.db import all_rows, scalar
from app.core.errors import ApiError, forbidden, not_found, validation
from app.core.http import Route, json_response, ok
from app.orders import service
from app.orders.schemas import QUANTITY_CEILING, OrderCreateBody, PayBody


def _load_visible_order(ctx) -> tuple[dict, bool, str | None]:
    """(order, caller_is_buyer, caller_role_in_org). 404 unless buyer or member."""
    user = ctx.user()
    order = service.load_order(ctx.db, ctx.path_id("order_id"))
    if order is None:
        raise not_found()
    if order["user_id"] == user["id"]:
        return order, True, None
    role = scalar(
        ctx.db,
        "SELECT role FROM memberships WHERE org_id = :org AND user_id = :u",
        org=order["org_id"], u=user["id"],
    )
    if role is None:
        raise not_found()
    access = visibility.access_for(ctx.db, order["org_id"], user["id"], role)
    if not visibility.covers_event(ctx.db, access, order["event_id"]):
        raise not_found()  # staff restricted to other teams' events
    return order, False, role


def _merge_lines(body: OrderCreateBody) -> tuple[dict[str, int], dict[str, list[str]]]:
    lines: dict[str, int] = {}
    seats: dict[str, list[str]] = {}
    for line in body.items:
        try:
            tt_id = str(uuid.UUID(line.ticket_type_id))
        except ValueError:
            raise validation("items.ticket_type_id: must be a ticket type id") from None
        if ("seats" in line.model_fields_set) == ("quantity" in line.model_fields_set):
            raise validation()
        if line.seats is not None:
            if any(re.fullmatch(r"[A-Za-z0-9-]{1,10}", label) is None for label in line.seats):
                raise validation()
            if tt_id in lines and tt_id not in seats:
                raise validation()
            seats.setdefault(tt_id, []).extend(s.upper() for s in line.seats)
            if len(set(seats[tt_id])) != len(seats[tt_id]):
                raise validation()
            lines[tt_id] = len(seats[tt_id])
        else:
            if tt_id in seats:
                raise validation()
            lines[tt_id] = min(lines.get(tt_id, 0) + line.quantity, QUANTITY_CEILING)
    return lines, seats


def create_order(ctx):
    user = ctx.user()
    event_id = ctx.path_id("event_id")
    if scalar(ctx.db, "SELECT id FROM events WHERE id = :id AND status = 'published'",
              id=event_id) is None:
        raise not_found()
    body = ctx.json(OrderCreateBody, big_ints=True)
    key = ctx.idempotency_key()
    lines, seats = _merge_lines(body)
    status, payload = service.create_order(ctx.db, user, event_id, key, lines, body.promo_code, seats)
    return json_response(status, payload)


def get_order(ctx):
    order, is_buyer, role = _load_visible_order(ctx)
    if not is_buyer:
        authz.require(role, "orders.view_org")
        return ok(service.detail(ctx.db, order))
    viewer = None if _member_sees_event(ctx, order) else ctx.user()["email"]
    return ok(service.detail(ctx.db, order, viewer))


def _member_sees_event(ctx, order) -> bool:
    """The buyer is also an org member who can see the order's event: every code shows."""
    role = scalar(ctx.db, "SELECT role FROM memberships WHERE org_id = :org AND user_id = :u",
                  org=order["org_id"], u=ctx.user()["id"])
    if role is None:
        return False
    access = visibility.access_for(ctx.db, order["org_id"], ctx.user()["id"], role)
    return visibility.covers_event(ctx.db, access, order["event_id"])


def pay_order(ctx):
    order, is_buyer, _role = _load_visible_order(ctx)
    if not is_buyer:
        raise forbidden()
    card = ctx.json(PayBody).card_number
    if card not in (service.APPROVED_CARD, service.DECLINED_CARD):
        raise ApiError(400, "invalid_card")
    result = service.pay(ctx.db, ctx.user(), order["id"], card)
    return result if isinstance(result, ApiError) else ok(result)


def cancel_order(ctx):
    order, is_buyer, _role = _load_visible_order(ctx)
    if not is_buyer:
        raise forbidden()
    result = service.cancel(ctx.db, order["id"])
    return result if isinstance(result, ApiError) else ok(result)


# ---------------------------------------------------------------- lists

def _order_page(ctx, page, rows: list[dict]):
    items = service.load_items(ctx.db, [r["id"] for r in rows])
    return ok(page.result(rows, lambda r: serializers.order(r, items[str(r["id"])])))


def my_orders(ctx):
    user = ctx.user()
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        f"SELECT {service.ORDER_COLUMNS} FROM orders"
        " WHERE user_id = :u AND seq > :after ORDER BY seq LIMIT :lim",
        u=user["id"], after=page.after, lim=page.fetch,
    )
    # Each item carries its tickets; codes of tickets someone else holds are hidden
    # (Addendum B, DECISIONS 110-111). The list is the buyer's view, even for members.
    ids = [r["id"] for r in rows[: page.limit]]
    items = service.load_items(ctx.db, ids)
    tickets = service.load_tickets_for(ctx.db, ids)
    return ok(page.result(rows, lambda r: serializers.order_with_tickets(
        r, items[str(r["id"])], tickets[str(r["id"])], user["email"])))


def my_tickets(ctx):
    user = ctx.user()
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        f"SELECT {service.TICKET_COLUMNS} FROM tickets"
        " WHERE holder_email = :em AND seq > :after ORDER BY seq LIMIT :lim",
        em=user["email"], after=page.after, lim=page.fetch,
    )
    return ok(page.result(rows, serializers.ticket))


def org_orders(ctx):
    org, access = visibility.load_access(ctx)
    access.require("orders.view_org")
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        f"SELECT {service.prefixed(service.ORDER_COLUMNS, 'o')}"
        " FROM orders o JOIN events e ON e.id = o.event_id"
        " WHERE o.org_id = :org AND o.seq > :after"
        " AND event_covered(e.team_id, :vis_all, CAST(:vis_teams AS uuid[]))"
        " ORDER BY o.seq LIMIT :lim",
        org=org["id"], after=page.after, lim=page.fetch, **access.params(),
    )
    return _order_page(ctx, page, rows)


ROUTES = [
    Route("POST", "/events/{event_id}/orders", create_order),
    Route("GET", "/orders/{order_id}", get_order),
    Route("POST", "/orders/{order_id}/pay", pay_order),
    Route("POST", "/orders/{order_id}/cancel", cancel_order),
    Route("GET", "/me/orders", my_orders),
    Route("GET", "/me/tickets", my_tickets),
    Route("GET", "/orgs/{org_id}/orders", org_orders),
]
