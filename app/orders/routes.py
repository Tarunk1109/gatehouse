"""Orders, payments and order reads.

Pipeline: auth (401) > event or order lookup (404) > role / buyer check (403) >
body and Idempotency-Key (413, 400) > service (409, 402 last).

Order visibility: the buyer (teams never matter, Addendum A rule 9), or a member
of the event's org who covers the event (visibility.covers_event). Everyone
else gets 404. A member who can see it but is not the buyer gets 403 on pay and
cancel.
"""
import uuid

from app import serializers
from app.core import authz, visibility
from app.core.db import all_rows, scalar
from app.core.errors import ApiError, forbidden, not_found, validation
from app.core.http import Route, json_response, ok
from app.orders import service
from app.orders.schemas import OrderCreateBody, PayBody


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


def _merge_lines(body: OrderCreateBody) -> dict[str, int]:
    lines: dict[str, int] = {}
    for line in body.items:
        try:
            tt_id = str(uuid.UUID(line.ticket_type_id))
        except ValueError:
            raise validation("items.ticket_type_id: must be a ticket type id") from None
        lines[tt_id] = lines.get(tt_id, 0) + line.quantity
    return lines


def create_order(ctx):
    user = ctx.user()
    event_id = ctx.path_id("event_id")
    if scalar(ctx.db, "SELECT id FROM events WHERE id = :id AND status = 'published'",
              id=event_id) is None:
        raise not_found()
    body = ctx.json(OrderCreateBody)
    key = ctx.idempotency_key()
    lines = _merge_lines(body)
    status, payload = service.create_order(ctx.db, user, event_id, key, lines)
    return json_response(status, payload)


def get_order(ctx):
    order, is_buyer, role = _load_visible_order(ctx)
    if not is_buyer:
        authz.require(role, "orders.view_org")
    return ok(service.detail(ctx.db, order))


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
        "SELECT id, seq, user_id, event_id, org_id, total_cents, status, expires_at, paid_at,"
        " card_last4, created_at FROM orders"
        " WHERE user_id = :u AND seq > :after ORDER BY seq LIMIT :lim",
        u=user["id"], after=page.after, lim=page.fetch,
    )
    return _order_page(ctx, page, rows)


def my_tickets(ctx):
    user = ctx.user()
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        "SELECT id, seq, order_id, event_id, ticket_type_id, holder_email, holder_name, code,"
        " price_cents, status, checked_in_at, created_at FROM tickets"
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
        "SELECT o.id, o.seq, o.user_id, o.event_id, o.org_id, o.total_cents, o.status,"
        " o.expires_at, o.paid_at, o.card_last4, o.created_at"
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
