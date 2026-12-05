"""Promo codes (Addendum B). Pipeline: auth (401) > org, event via visibility, promo
scoped by its event (404) > role (403) > body (413, 400) > service (409)."""
import uuid

from app import serializers
from app.core import visibility
from app.core.db import all_rows
from app.core.errors import not_found, validation
from app.core.http import Route, created, ok
from app.core.timeutil import parse_utc
from app.promos import service
from app.promos.schemas import BIGINT_MAX, PromoCreateBody, PromoPatchBody


def _ticket_type_ids(ctx, event_id, raw: list[str]) -> list[str]:
    """This event's ticket types, deduplicated, in creation order. Anything else is 400."""
    ids = set()
    for value in raw:
        try:
            ids.add(str(uuid.UUID(value)))
        except ValueError:
            raise validation("ticket_type_ids: must be ticket types of this event") from None
    if not ids:
        return []
    rows = all_rows(
        ctx.db,
        "SELECT id FROM ticket_types WHERE event_id = :e AND id = ANY(CAST(:ids AS uuid[]))"
        " ORDER BY seq",
        e=event_id, ids=sorted(ids),
    )
    if len(rows) != len(ids):
        raise validation("ticket_type_ids: must be ticket types of this event")
    return [str(r["id"]) for r in rows]


def _time(value, name):
    return parse_utc(value, name) if value is not None else None


def create_promo(ctx):
    _org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    access.require("events.write")
    body = ctx.json(PromoCreateBody)
    if not service.CODE_RE.match(body.code):
        raise validation("code: 4 to 32 letters, digits or hyphens")
    if body.discount_type not in ("percent", "amount"):
        raise validation("discount_type: must be percent or amount")
    if body.discount_type == "percent" and not 1 <= body.discount_value <= 100:
        raise validation("discount_value: must be between 1 and 100")
    if body.discount_type == "amount" and not 1 <= body.discount_value <= BIGINT_MAX:
        raise validation("discount_value: must be a positive integer")
    starts_at, ends_at = _time(body.starts_at, "starts_at"), _time(body.ends_at, "ends_at")
    if starts_at is not None and ends_at is not None and ends_at <= starts_at:
        raise validation("ends_at: must be after starts_at")
    fields = {
        "code": body.code.upper(),
        "discount_type": body.discount_type,
        "discount_value": body.discount_value,
        "max_redemptions": body.max_redemptions,
        "ticket_type_ids": _ticket_type_ids(ctx, event["id"], body.ticket_type_ids),
        "starts_at": starts_at,
        "ends_at": ends_at,
        "active": body.active,
    }
    promo = service.create(ctx.db, event, fields)
    return created({"promo_code": serializers.promo_code(promo)})


def list_promos(ctx):
    _org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    access.require("events.view")
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        f"SELECT {service.COLUMNS} FROM promo_codes"
        " WHERE event_id = :e AND seq > :after ORDER BY seq LIMIT :lim",
        e=event["id"], after=page.after, lim=page.fetch,
    )
    return ok(page.result(rows, serializers.promo_code))


def patch_promo(ctx):
    _org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    promo = service.load(ctx.db, event["id"], ctx.path_id("promo_id"))
    if promo is None:
        raise not_found()
    access.require("events.write")
    body = ctx.json(PromoPatchBody)
    fields = {name: getattr(body, name) for name in body.model_fields_set}
    if "ends_at" in fields:
        fields["ends_at"] = _time(fields["ends_at"], "ends_at")
        if fields["ends_at"] is not None and promo["starts_at"] is not None \
                and fields["ends_at"] <= promo["starts_at"]:
            raise validation("ends_at: must be after starts_at")
    promo = service.update(ctx.db, event["id"], promo["id"], fields)
    return ok({"promo_code": serializers.promo_code(promo)})


ROUTES = [
    Route("POST", "/orgs/{org_id}/events/{event_id}/promo-codes", create_promo),
    Route("GET", "/orgs/{org_id}/events/{event_id}/promo-codes", list_promos),
    Route("PATCH", "/orgs/{org_id}/events/{event_id}/promo-codes/{promo_id}", patch_promo),
]
