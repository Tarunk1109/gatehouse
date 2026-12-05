"""Refunds. Pipeline: auth (401) > org and order via visibility (404) > owner or a
lead of the order's event (403) > body and Idempotency-Key (413, 400) > service
(400 foreign ticket, then 409s)."""
import uuid

from app.core import visibility
from app.core.errors import validation
from app.core.http import Route, json_response
from app.refunds import service
from app.refunds.schemas import RefundBody


def _ticket_ids(body: RefundBody) -> list[str]:
    ids: list[str] = []
    for raw in body.ticket_ids:
        try:
            ids.append(str(uuid.UUID(raw)))
        except ValueError:
            raise validation("ticket_ids: must be ticket ids") from None
    return sorted(set(ids))


def create_refund(ctx):
    _org, access = visibility.load_access(ctx)
    order = visibility.load_org_order(ctx, access)
    access.require_leads(order)  # owners lead everything; leads only their events
    body = ctx.json(RefundBody)
    key = ctx.idempotency_key()
    status, payload = service.refund(ctx.db, ctx.user(), order["id"], key, _ticket_ids(body))
    return json_response(status, payload)


ROUTES = [
    Route("POST", "/orgs/{org_id}/orders/{order_id}/refunds", create_refund),
]
