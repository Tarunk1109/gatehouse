"""Waitlist routes (authenticated; not org routes, so teams never apply).

Pipeline: auth (401) > published event and its ticket type (404) > service (409).
"""
from app import serializers
from app.core.db import scalar
from app.core.errors import not_found
from app.core.http import Route, created, no_content, ok
from app.waitlist import service


def _target(ctx) -> tuple[dict, str, str]:
    """(user, event_id, tt_id): 404 unless the event is published and owns the ticket type."""
    user = ctx.user()
    event_id = ctx.path_id("event_id")
    tt_id = ctx.path_id("tt_id")
    found = scalar(
        ctx.db,
        "SELECT tt.id FROM ticket_types tt JOIN events e ON e.id = tt.event_id"
        " WHERE tt.id = :tt AND e.id = :e AND e.status = 'published'",
        tt=tt_id, e=event_id,
    )
    if found is None:
        raise not_found()
    return user, event_id, tt_id


def join(ctx):
    user, event_id, tt_id = _target(ctx)
    return created(serializers.waitlist_position(service.join(ctx.db, user["id"], event_id, tt_id)))


def leave(ctx):
    user, event_id, tt_id = _target(ctx)
    service.leave(ctx.db, user["id"], event_id, tt_id)
    return no_content()


def my_position(ctx):
    user, _event_id, tt_id = _target(ctx)
    pos = service.position(ctx.db, tt_id, user["id"])
    if pos is None:
        raise not_found()
    return ok(serializers.waitlist_position(pos))


ROUTES = [
    Route("POST", "/events/{event_id}/ticket-types/{tt_id}/waitlist", join),
    Route("DELETE", "/events/{event_id}/ticket-types/{tt_id}/waitlist", leave),
    Route("GET", "/events/{event_id}/ticket-types/{tt_id}/waitlist/me", my_position),
]
