"""ASGI app: fixed router list, exception handlers, worker lifecycle."""
import logging
from contextlib import asynccontextmanager

import anyio.to_thread
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.attendees import routes as attendees
from app.auth import routes as auth
from app.checkin import routes as checkin
from app.core.errors import not_found, validation
from app.core.http import Route, endpoint, error_response, ok
from app.covers import routes as covers
from app.events import routes as events
from app.ledger import routes as ledger
from app.orders import routes as orders
from app.orgs import routes as orgs
from app.promos import routes as promos
from app.refunds import routes as refunds
from app.settings import settings
from app.teams import routes as teams
from app.transfers import routes as transfers
from app.waitlist import routes as waitlist
from app.webhooks import routes as webhooks
from app.worker import loop

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def health(ctx):
    return ok({"status": "ok"})


ROUTERS: tuple[list[Route], ...] = (
    [Route("GET", "/health", health)],
    auth.ROUTES,
    orgs.ROUTES,
    teams.ROUTES,
    events.ROUTES,
    promos.ROUTES,
    orders.ROUTES,
    transfers.ROUTES,
    refunds.ROUTES,
    ledger.ROUTES,
    waitlist.ROUTES,
    checkin.ROUTES,
    attendees.ROUTES,
    covers.ROUTES,
    webhooks.ROUTES,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    anyio.to_thread.current_default_thread_limiter().total_tokens = 16
    stop = loop.start()
    try:
        yield
    finally:
        stop.set()


app = FastAPI(
    lifespan=lifespan,
    # A trailing-slash 307 would bypass the error envelope; unmatched paths are 404.
    redirect_slashes=False,
    docs_url="/api/docs" if settings.enable_docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.enable_docs else None,
)

for router in ROUTERS:
    for r in router:
        app.add_api_route("/api" + r.path, endpoint(r), methods=[r.method], include_in_schema=False)


if settings.enable_docs:
    from app.openapi import install

    install(app, ROUTERS)


@app.exception_handler(StarletteHTTPException)
async def http_exception(_request, _exc):
    # Unknown route and wrong method are both 404 not_found.
    return error_response(not_found())


@app.exception_handler(RequestValidationError)
async def request_validation(_request, _exc):
    return error_response(validation())
