"""Events, ticket types and the public catalogue.

Pipeline: auth > org, event (scoped by org AND team visibility), ticket type
lookups scoped by parent (404) > role (403) > body (413, 400) > body team_id
(404) > team rights (403) > semantic 400s > service (409).
"""
import re

from app import serializers
from app.core import visibility
from app.core.db import all_rows
from app.core.errors import forbidden, not_found, validation
from app.core.http import Route, created, ok
from app.events import service
from app.teams import service as teams
from app.events.schemas import (
    EventCreateBody, EventPatchBody, TicketTypeCreateBody, TicketTypePatchBody,
)


def _body_team(ctx, org, raw: str | None):
    """A team_id from a body: None for no team, else a team of this org (404)."""
    if raw is None:
        return None
    team = teams.load_team(ctx.db, org["id"], teams.body_id(raw))
    if team is None:
        raise not_found()
    return team["id"]


def _sent(body) -> dict:
    return {name: getattr(body, name) for name in body.model_fields_set}


# ---------------------------------------------------------------- org events

def create_event(ctx):
    org, access = visibility.load_access(ctx)
    access.require("events.write")
    body = ctx.json(EventCreateBody)
    # Semantic 400s (zone, format, DST gap, order) before the team lookup and rights (decision 86).
    service.resolve_times(body.timezone, body.starts_at_local, body.ends_at_local)
    team_id = _body_team(ctx, org, body.team_id)
    if not access.covers_team(team_id):
        raise forbidden()  # staff in teams: no team, or a team whose events they cover
    event = service.create_event(ctx.db, org["id"], ctx.user()["id"], body.title,
                                 body.description, body.timezone, body.starts_at_local,
                                 body.ends_at_local, team_id, body.tax_rate_bps)
    return created({"event": serializers.event(event)})


def list_events(ctx):
    org, access = visibility.load_access(ctx)
    access.require("events.view")
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        "SELECT e.id, e.seq, e.org_id, e.team_id, e.title, e.description, e.timezone,"
        " e.starts_at_local, e.ends_at_local, e.starts_at, e.ends_at, e.status, e.tax_rate_bps, e.created_at,"
        " EXISTS (SELECT 1 FROM event_covers c WHERE c.event_id = e.id) AS has_cover"
        " FROM events e WHERE e.org_id = :org AND e.seq > :after"
        " AND event_covered(e.team_id, :vis_all, CAST(:vis_teams AS uuid[]))"
        " ORDER BY e.seq LIMIT :lim",
        org=org["id"], after=page.after, lim=page.fetch, **access.params(),
    )
    return ok(page.result(rows, serializers.event))


def get_event(ctx):
    org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    access.require("events.view")
    return ok(serializers.event_detail(event, service.list_ticket_types(ctx.db, event["id"])))


def patch_event(ctx):
    org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    access.require("events.write")
    fields = _sent(ctx.json(EventPatchBody))
    service.merge_event(event, fields)  # 400s (zone, format, DST gap, order) before team checks
    if "team_id" in fields:
        new_team = _body_team(ctx, org, fields["team_id"])
        if _same_team(new_team, event["team_id"]):
            del fields["team_id"]  # sending the current value is a no-op
        elif not service.can_move_team(access, event["team_id"], new_team):
            raise forbidden()
        else:
            fields["team_id"] = new_team
    event = service.update_event(ctx.db, org["id"], ctx.user()["id"], event["id"], fields)
    return ok({"event": serializers.event(event)})


def _same_team(a, b) -> bool:
    return (str(a) if a is not None else None) == (str(b) if b is not None else None)


def publish_event(ctx):
    org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    access.require("events.write")
    event = service.publish_event(ctx.db, org["id"], event["id"])
    return ok({"event": serializers.event(event)})


def cancel_event(ctx):
    org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    access.require("events.cancel")
    event = service.cancel_event(ctx.db, org["id"], event["id"])  # any body is ignored
    return ok({"event": serializers.event(event)})


# ---------------------------------------------------------------- ticket types

def create_ticket_type(ctx):
    org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    access.require("events.write")
    body = ctx.json(TicketTypeCreateBody)
    window = service.parse_window(_sent(body))
    service.check_window(window.get("sales_start"), window.get("sales_end"))
    tt = service.create_ticket_type(ctx.db, event, body.name, body.price_cents, body.quantity,
                                    body.max_per_order, window, body.fee_cents, body.seats)
    return created({"ticket_type": serializers.ticket_type(tt)})


def patch_ticket_type(ctx):
    org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    tt = service.load_ticket_type(ctx.db, event["id"], ctx.path_id("tt_id"))
    if tt is None:
        raise not_found()
    access.require("events.write")
    fields = _sent(ctx.json(TicketTypePatchBody))
    if tt["seated"] and "quantity" in fields:
        raise validation()
    window = service.parse_window(fields)
    service.check_window(window.get("sales_start", tt["sales_start"]),
                         window.get("sales_end", tt["sales_end"]))
    tt = service.update_ticket_type(ctx.db, event["id"], tt["id"], fields, window)
    return ok({"ticket_type": serializers.ticket_type(tt)})


# ---------------------------------------------------------------- public catalogue

_SLUG_RE = re.compile(r"\A[a-z0-9-]{3,40}\Z")

# Public routes never call ctx.user(): the Authorization header is ignored.

def public_list_events(ctx):
    page = ctx.page()
    slug = ctx.query.get("org")
    if slug is None:
        rows = all_rows(
            ctx.db,
            "SELECT e.id, e.seq, e.org_id, e.team_id, e.title, e.description, e.timezone,"
            " e.starts_at_local, e.ends_at_local, e.starts_at, e.ends_at, e.status, e.tax_rate_bps, e.created_at,"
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
            "SELECT e.id, e.seq, e.org_id, e.team_id, e.title, e.description, e.timezone,"
            " e.starts_at_local, e.ends_at_local, e.starts_at, e.ends_at, e.status, e.tax_rate_bps, e.created_at,"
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


def public_seats(ctx):
    event = service.load_public_event(ctx.db, ctx.path_id("event_id"))
    if event is None:
        raise not_found()
    tt = service.load_ticket_type(ctx.db, event["id"], ctx.path_id("tt_id"))
    if tt is None or not tt["seated"]:
        raise not_found()
    page = ctx.page()
    rows = all_rows(ctx.db, "SELECT seq, label, state FROM seats"
                    " WHERE ticket_type_id = :tt AND seq > :after ORDER BY seq LIMIT :lim",
                    tt=tt["id"], after=page.after, lim=page.fetch)
    return ok(page.result(rows, serializers.seat))


ROUTES = [
    Route("GET", "/events/{event_id}/ticket-types/{tt_id}/seats", public_seats),
    Route("POST", "/orgs/{org_id}/events", create_event),
    Route("GET", "/orgs/{org_id}/events", list_events),
    Route("GET", "/orgs/{org_id}/events/{event_id}", get_event),
    Route("PATCH", "/orgs/{org_id}/events/{event_id}", patch_event),
    Route("POST", "/orgs/{org_id}/events/{event_id}/publish", publish_event),
    Route("POST", "/orgs/{org_id}/events/{event_id}/cancel", cancel_event),
    Route("POST", "/orgs/{org_id}/events/{event_id}/ticket-types", create_ticket_type),
    Route("PATCH", "/orgs/{org_id}/events/{event_id}/ticket-types/{tt_id}", patch_ticket_type),
    Route("GET", "/events", public_list_events),
    Route("GET", "/events/{event_id}", public_get_event),
]
