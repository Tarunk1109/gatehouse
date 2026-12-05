"""Check-in. Pipeline: auth > org + event via visibility (404) > role (403) >
body (413, 400) > service (404 unknown code, 409)."""
from app import serializers
from app.core import visibility
from app.core.http import Route, ok
from app.checkin import service
from app.checkin.schemas import CheckInBody


def check_in(ctx):
    _org, access = visibility.load_access(ctx)
    event = visibility.load_event(ctx, access)
    access.require("checkin")
    body = ctx.json(CheckInBody)
    ticket = service.check_in(ctx.db, event, body.code)
    return ok({"ticket": serializers.ticket(ticket)})


ROUTES = [
    Route("POST", "/orgs/{org_id}/events/{event_id}/check-in", check_in),
]
