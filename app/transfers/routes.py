"""Ticket routes for the current holder (Addendum B). Pipeline: auth (401) >
ticket held by the caller (404 for anyone else, org members included) > body
(413, 400) > service (404 if the holder changed meanwhile, then 409s)."""
from app import serializers
from app.core.errors import not_found, validation
from app.core.http import Route, ok
from app.transfers import service
from app.transfers.schemas import TransferBody


def _held(ctx) -> dict:
    user = ctx.user()
    ticket = service.load_held(ctx.db, ctx.path_id("ticket_id"), user["email"])
    if ticket is None:
        raise not_found()
    return ticket


def get_ticket(ctx):
    return ok({"ticket": serializers.ticket(_held(ctx))})


def transfer_ticket(ctx):
    ticket = _held(ctx)
    to_email = ctx.json(TransferBody).to_email
    if to_email == ticket["holder_email"]:
        raise validation("to_email: must differ from the current holder's email")
    updated = service.transfer(ctx.db, ctx.user(), ticket, to_email)
    # The caller is now the previous holder: no code (Addendum B "Who sees the code").
    return ok({"ticket": serializers.ticket_for_viewer(updated, ctx.user()["email"])})


ROUTES = [
    Route("GET", "/tickets/{ticket_id}", get_ticket),
    Route("POST", "/tickets/{ticket_id}/transfer", transfer_ticket),
]
