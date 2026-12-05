"""Opt-in input documentation; never participates in request validation.

Raw handlers keep their auth/lookup/role/validation ordering. Response schemas
are deliberately omitted: serializers remain the sole response-shape source.
"""
import re
from collections.abc import Iterable

from fastapi import FastAPI
from pydantic.json_schema import models_json_schema
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.attendees import routes as attendees
from app.auth import routes as auth
from app.checkin import routes as checkin
from app.core.http import Route
from app.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from app.covers import routes as covers
from app.events import routes as events
from app.ledger import routes as ledger
from app.orders import routes as orders
from app.orgs import routes as orgs
from app.promos import routes as promos
from app.refunds import routes as refunds
from app.teams import routes as teams
from app.transfers import routes as transfers
from app.webhooks import routes as webhooks


_JSON_MODELS = {
    auth.register: auth.RegisterBody,
    auth.login: auth.LoginBody,
    orgs.create_org: orgs.OrgCreateBody,
    orgs.add_member: orgs.MemberAddBody,
    orgs.patch_member: orgs.MemberPatchBody,
    teams.create_team: teams.TeamCreateBody,
    teams.patch_team: teams.TeamPatchBody,
    teams.add_team_member: teams.TeamMemberAddBody,
    events.create_event: events.EventCreateBody,
    events.patch_event: events.EventPatchBody,
    events.create_ticket_type: events.TicketTypeCreateBody,
    events.patch_ticket_type: events.TicketTypePatchBody,
    promos.create_promo: promos.PromoCreateBody,
    promos.patch_promo: promos.PromoPatchBody,
    orders.create_order: orders.OrderCreateBody,
    orders.pay_order: orders.PayBody,
    transfers.transfer_ticket: transfers.TransferBody,
    refunds.create_refund: refunds.RefundBody,
    checkin.check_in: checkin.CheckInBody,
    webhooks.create: webhooks.Body,
}
_PUBLIC = {
    auth.register, auth.login, events.public_list_events,
    events.public_get_event, events.public_seats, covers.serve,
}
_PAGINATED = {
    orgs.list_orgs, orgs.list_members, teams.list_teams, teams.list_team_members,
    events.list_events, events.public_list_events, events.public_seats,
    promos.list_promos, orders.my_orders, orders.my_tickets, orders.org_orders,
    ledger.get_ledger, attendees.listing, webhooks.listing, webhooks.deliveries,
}
_IDEMPOTENT = {orders.create_order, refunds.create_refund}


def _parameter(name: str, location: str, schema: dict, **extra) -> dict:
    return {
        "name": name, "in": location, "required": location == "path",
        "schema": schema, **extra,
    }


def build_schema(app: FastAPI, routers: Iterable[Iterable[Route]]) -> dict:
    """Document the same fixed route list used by the raw-request dispatcher."""
    refs, definitions = models_json_schema(
        [(model, "validation") for model in dict.fromkeys(_JSON_MODELS.values())],
        ref_template="#/components/schemas/{model}",
    )
    paths = {}
    for router in routers:
        for route in router:
            handler = route.handler
            parameters = [
                _parameter(name, "path", {"type": "string"})
                for name in re.findall(r"\{([^}]+)\}", route.path)
            ]
            if handler in _PAGINATED:
                parameters.extend(_page_parameters())
            if handler is events.public_list_events:
                parameters.append(_parameter("org", "query", {"type": "string"}))
            if handler is attendees.listing:
                parameters.append(_parameter("q", "query", {"type": "string", "maxLength": 10000}))
            if handler in _IDEMPOTENT:
                parameters.append(_parameter(
                    "Idempotency-Key", "header",
                    {"type": "string", "minLength": 1, "maxLength": 255, "pattern": "^[ -~]+$"},
                    required=True,
                    description="Required by the handler after authentication and resource/role checks.",
                ))
            operation = {
                "operationId": handler.__module__.replace(".", "_") + "_" + handler.__name__,
                "parameters": parameters,
                "security": [] if handler in _PUBLIC or route.path == "/health" else [{"bearerAuth": []}],
                "responses": {"default": {"description": "Handler response; shape defined by app/serializers.py."}},
            }
            if handler in _JSON_MODELS:
                operation["requestBody"] = {
                    "required": True,
                    "content": {"application/json": {"schema": refs[(_JSON_MODELS[handler], "validation")]}},
                }
            elif route.multipart:
                operation["requestBody"] = {
                    "required": True,
                    "content": {"multipart/form-data": {"schema": {
                        "type": "object", "required": ["file"],
                        "properties": {"file": {"type": "string", "format": "binary"}},
                    }}},
                }
            paths.setdefault("/api" + route.path, {})[route.method.lower()] = operation
    return {
        "openapi": app.openapi_version,
        "info": {"title": app.title, "version": app.version},
        "paths": paths,
        "components": {
            "schemas": definitions["$defs"],
            "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}},
        },
    }


def _page_parameters() -> list[dict]:
    return [
        _parameter("limit", "query", {"type": "integer", "minimum": 1, "default": DEFAULT_LIMIT},
                   description=f"Positive integer; values above {MAX_LIMIT} are clamped."),
        _parameter("cursor", "query", {"type": "string"},
                   description="Opaque next_cursor returned by an earlier page."),
    ]


def install(app: FastAPI, routers: Iterable[Iterable[Route]]) -> None:
    """Called only when ENABLE_DOCS=1; both URLs serve the same cached schema."""
    def openapi() -> dict:
        if app.openapi_schema is None:
            app.openapi_schema = build_schema(app, routers)
        return app.openapi_schema

    app.openapi = openapi

    async def compatibility_alias(_request: Request) -> JSONResponse:
        return JSONResponse(app.openapi())

    app.add_route("/api/openapi.json", compatibility_alias, methods=["GET"], include_in_schema=False)
