"""Events, ticket types and the public catalogue.

Pipeline: auth > org, event, ticket type lookups scoped by parent (404) >
role (403) > body (413, 400) > service (409).
"""
import re

from app import serializers
from app.core import authz
from app.core.db import all_rows
from app.core.errors import not_found
from app.core.http import Route, created, ok
from app.events import service
from app.events.schemas import (
    EventCreateBody, EventPatchBody, TicketTypeCreateBody, TicketTypePatchBody,
)


def _load_event(ctx, org) -> dict:
    event = service.load_event(ctx.db, org["id"], ctx.path_id("event_id"))
    if event is None:
        raise not_found()
    return event


def _sent(body) -> dict:
    return {name: getattr(body, name) for name in body.model_fields_set}


# ---------------------------------------------------------------- org events

def create_event(ctx):
    org, role = authz.load_org_member(ctx)
    authz.require(role, "events.write")
    body = ctx.json(EventCreateBody)
    event = service.create_event(ctx.db, org["id"], body.title, body.description, body.timezone,
                                 body.starts_at_local, body.ends_at_local)
    return created({"event": serializers.event(event)})


def list_events(ctx):
    org, role = authz.load_org_member(ctx)
    authz.require(role, "events.view")
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        "SELECT e.id, e.seq, e.org_id, e.title, e.description, e.timezone,"
        " e.starts_at_local, e.ends_at_local, e.starts_at, e.ends_at, e.status, e.created_at,"
        " EXISTS (SELECT 1 FROM event_covers c WHERE c.event_id = e.id) AS has_cover"
        " FROM events e WHERE e.org_id = :org AND e.seq > :after"
        " ORDER BY e.seq LIMIT :lim",
        org=org["id"], after=page.after, lim=page.fetch,
    )
    return ok(page.result(rows, serializers.event))


def get_event(ctx):
    org, role = authz.load_org_member(ctx)
    event = _load_event(ctx, org)
    authz.require(role, "events.view")
    return ok(serializers.event_detail(event, service.list_ticket_types(ctx.db, event["id"])))


def patch_event(ctx):
    org, role = authz.load_org_member(ctx)
    event = _load_event(ctx, org)
    authz.require(role, "events.write")
    fields = _sent(ctx.json(EventPatchBody))
    service.merge_event(event, fields)  # 400s (zone, format, DST gap, order) before any 409
    event = service.update_event(ctx.db, org["id"], event["id"], fields)
    return ok({"event": serializers.event(event)})


def publish_event(ctx):
    org, role = authz.load_org_member(ctx)
    event = _load_event(ctx, org)
    authz.require(role, "events.write")
    event = service.publish_event(ctx.db, org["id"], event["id"])
    return ok({"event": serializers.event(event)})


# ---------------------------------------------------------------- ticket types

def create_ticket_type(ctx):
    org, role = authz.load_org_member(ctx)
    event = _load_event(ctx, org)
    authz.require(role, "events.write")
    body = ctx.json(TicketTypeCreateBody)
    window = service.parse_window(_sent(body))
    service.check_window(window.get("sales_start"), window.get("sales_end"))
    tt = service.create_ticket_type(ctx.db, event, body.name, body.price_cents, body.quantity,
                                    body.max_per_order, window)
    return created({"ticket_type": serializers.ticket_type(tt)})


def patch_ticket_type(ctx):
    org, role = authz.load_org_member(ctx)
    event = _load_event(ctx, org)
    tt = service.load_ticket_type(ctx.db, event["id"], ctx.path_id("tt_id"))
    if tt is None:
        raise not_found()
    authz.require(role, "events.write")
    fields = _sent(ctx.json(TicketTypePatchBody))
    window = service.parse_window(fields)
    service.check_window(window.get("sales_start", tt["sales_start"]),
                         window.get("sales_end", tt["sales_end"]))
    tt = service.update_ticket_type(ctx.db, event["id"], tt["id"], fields, window)
    return ok({"ticket_type": serializers.ticket_type(tt)})


# ---------------------------------------------------------------- public catalogue

_SLUG_RE = re.compile(r"^[a-z0-9-]{3,40}$")

# Public routes never call ctx.user(): the Authorization header is ignored.

def public_list_events(ctx):
    page = ctx.page()
    slug = ctx.query.get("org")
    if slug is None:
        rows = all_rows(
            ctx.db,
            "SELECT e.id, e.seq, e.org_id, e.title, e.description, e.timezone,"
            " e.starts_at_local, e.ends_at_local, e.starts_at, e.ends_at, e.status, e.created_at,"
            " EXISTS (SELECT 1 FROM event_covers c WHERE c.event_id = e.id) AS has_cover"
            " FROM events e WHERE e.status = 'published' AND e.seq > :after"
            " ORDER BY e.seq LIMIT :lim",
            after=page.after, lim=page.fetch,
        )
    elif not _SLUG_RE.match(slug):
        rows = []  # cannot be a real slug (also keeps NUL and odd bytes away from SQL)
    else:
        rows = all_rows(
            ctx.db,
            "SELECT e.id, e.seq, e.org_id, e.title, e.description, e.timezone,"
            " e.starts_at_local, e.ends_at_local, e.starts_at, e.ends_at, e.status, e.created_at,"
            " EXISTS (SELECT 1 FROM event_covers c WHERE c.event_id = e.id) AS has_cover"
            " FROM events e JOIN organizations o ON o.id = e.org_id"
            " WHERE o.slug = :slug AND e.status = 'published' AND e.seq > :after"
            " ORDER BY e.seq LIMIT :lim",
            slug=slug, after=page.after, lim=page.fetch,
        )
    return ok(page.result(rows, serializers.event))


def public_get_event(ctx):
    event = service.load_public_event(ctx.db, ctx.path_id("event_id"))
    if event is None:
        raise not_found()
    return ok(serializers.event_detail(event, service.list_ticket_types(ctx.db, event["id"])))


ROUTES = [
    Route("POST", "/orgs/{org_id}/events", create_event),
    Route("GET", "/orgs/{org_id}/events", list_events),
    Route("GET", "/orgs/{org_id}/events/{event_id}", get_event),
    Route("PATCH", "/orgs/{org_id}/events/{event_id}", patch_event),
    Route("POST", "/orgs/{org_id}/events/{event_id}/publish", publish_event),
    Route("POST", "/orgs/{org_id}/events/{event_id}/ticket-types", create_ticket_type),
    Route("PATCH", "/orgs/{org_id}/events/{event_id}/ticket-types/{tt_id}", patch_ticket_type),
    Route("GET", "/events", public_list_events),
    Route("GET", "/events/{event_id}", public_get_event),
]
