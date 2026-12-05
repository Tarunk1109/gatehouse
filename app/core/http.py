"""Route wrapper, request context and response helpers.

Every route is `async def endpoint(request)`. It reads the raw body with a
per-route cap (recording oversize without raising), optionally pre-parses a
multipart upload, then runs the sync handler in the threadpool.

Handlers take a Ctx and run, in this order:
  1. ctx.user()                       -> 401
  2. parent-scoped loads / ctx.path_id -> 404
  3. authz.require(role, action)      -> 403
  4. ctx.json() / ctx.file() / query  -> 413, 400
  5. service call                     -> 409 (402 last)

Raising ApiError rolls back. Returning an ApiError commits first, then responds
(used for "expire the order, commit, then 409" and for recording login failures).
Returning a Response commits. Deadlocks and serialization failures are retried.
"""
import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy.engine import Connection
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response

from app.core import authz
from app.core.db import engine, is_retryable
from app.core.errors import ApiError, not_found, too_large, unauthenticated, validation
from app.core.pagination import Page, parse_page
from app.core.validation import StrictModel, parse_model

log = logging.getLogger("gatehouse")

JSON_MAX_BYTES = 1024 * 1024
_DRAIN_LIMIT = 16 * 1024 * 1024  # stop reading an oversize body after this much
_MAX_ATTEMPTS = 3
_IDEM_RE = re.compile(r"\A[\x20-\x7e]{1,255}\Z")

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


# ---------------------------------------------------------------- responses

def _dumps(body: Any) -> bytes:
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def json_response(status: int, body: Any) -> Response:
    return Response(_dumps(body), status_code=status, media_type="application/json",
                    headers=SECURITY_HEADERS)


def ok(body: Any) -> Response:
    return json_response(200, body)


def created(body: Any) -> Response:
    return json_response(201, body)


def no_content() -> Response:
    return Response(status_code=204, headers=SECURITY_HEADERS)


def error_response(err: ApiError) -> Response:
    return json_response(err.status, err.body())


def internal_error() -> Response:
    return error_response(ApiError(500, "internal_error"))


# ---------------------------------------------------------------- routes

@dataclass(frozen=True)
class Route:
    method: str
    path: str  # relative to /api, e.g. "/orgs/{org_id}"
    handler: Callable[["Ctx"], Any]
    max_body: int = JSON_MAX_BYTES
    multipart: bool = False


# ---------------------------------------------------------------- context

_UNSET = object()


class Ctx:
    def __init__(self, request: Request, body: bytes, oversize: bool,
                 upload: bytes | None, upload_error: str | None):
        self.request = request
        self.headers = request.headers
        self.query = request.query_params
        self._path = request.path_params
        self._body = body
        self._oversize = oversize
        self._upload = upload
        self._upload_error = upload_error
        self._conn: Connection | None = None
        self._user: Any = _UNSET
        self.token_hash: bytes | None = None

    # -- database (opened lazily so CPU work like hashing holds no connection)
    @property
    def db(self) -> Connection:
        if self._conn is None:
            self._conn = engine.connect()
            self._conn.begin()
        return self._conn

    def release_db(self) -> None:
        """Roll back and return the connection before slow non-DB work; nothing may
        have been written yet. The next `db` access opens a fresh transaction."""
        self._close()

    def _commit(self) -> None:
        if self._conn is not None:
            self._conn.commit()

    def _close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.rollback()
            finally:
                self._conn.close()
                self._conn = None

    # -- step 1: authentication
    def user(self) -> dict:
        if self._user is _UNSET:
            found = authz.authenticate(self.db, self.headers.get("authorization"))
            if found is None:
                self._user = None
            else:
                self._user, self.token_hash = found
        if self._user is None:
            raise unauthenticated()
        return self._user

    # -- step 2: path ids (malformed id is 404, never 400)
    def path_id(self, name: str) -> str:
        raw = self._path.get(name, "")
        if len(raw) > 64:
            raise not_found()
        try:
            return str(uuid.UUID(raw))
        except (ValueError, AttributeError, TypeError):
            raise not_found() from None

    # -- step 4: input
    def json(self, model: type[StrictModel], *, big_ints: bool = False) -> Any:
        if self._oversize:
            raise too_large()
        return parse_model(model, self._body, big_ints=big_ints)

    def file(self) -> bytes:
        """The `file` field of a multipart upload."""
        if self._oversize:
            raise too_large()
        if self._upload_error is not None or self._upload is None:
            raise validation(self._upload_error or "file: a file upload is required")
        return self._upload

    def page(self) -> Page:
        return parse_page(self.query)

    def idempotency_key(self) -> str:
        key = self.headers.get("idempotency-key")
        if key is None or not _IDEM_RE.match(key):
            raise validation("Idempotency-Key: header is required, 1 to 255 printable ASCII characters")
        return key


# ---------------------------------------------------------------- execution

def _execute(route: Route, request: Request, body: bytes, oversize: bool,
             upload: bytes | None, upload_error: str | None) -> Response:
    for attempt in range(_MAX_ATTEMPTS):
        ctx = Ctx(request, body, oversize, upload, upload_error)
        try:
            result = route.handler(ctx)
            ctx._commit()
            if isinstance(result, ApiError):
                return error_response(result)
            return result
        except ApiError as err:
            return error_response(err)
        except Exception as exc:  # noqa: BLE001
            if is_retryable(exc) and attempt + 1 < _MAX_ATTEMPTS:
                continue
            # Class and route only: exception text can carry SQL or user input.
            log.error("unhandled %s on %s %s", type(exc).__name__, route.method, route.path)
            return internal_error()
        finally:
            ctx._close()
    return internal_error()


async def _read_body(request: Request, cap: int) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    size = 0
    oversize = False
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > cap:
        oversize = True
    async for chunk in request.stream():
        size += len(chunk)
        if oversize or size > cap:
            oversize = True
            chunks = []
            if size > cap + _DRAIN_LIMIT:
                break
            continue
        chunks.append(chunk)
    return b"".join(chunks), oversize


async def _parse_upload(request: Request, body: bytes) -> tuple[bytes | None, str | None]:
    ctype = request.headers.get("content-type", "")
    if not ctype.lower().startswith("multipart/form-data"):
        return None, "body must be multipart/form-data with a file field"
    sent = False

    async def receive() -> dict:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    replay = Request(request.scope, receive)
    try:
        form = await replay.form(max_files=4, max_fields=32)
    except Exception:  # noqa: BLE001 - any parse failure is a client error
        return None, "malformed multipart body"
    try:
        item = form.get("file")
        if not isinstance(item, UploadFile):
            return None, "file: a file upload is required"
        return await item.read(), None
    finally:
        await form.close()


def endpoint(route: Route):
    async def handle(request: Request) -> Response:
        try:
            body, oversize = await _read_body(request, route.max_body)
        except ClientDisconnect:
            return error_response(validation())
        upload = upload_error = None
        if route.multipart and not oversize:
            upload, upload_error = await _parse_upload(request, body)
            body = b""
        return await run_in_threadpool(_execute, route, request, body, oversize, upload, upload_error)

    handle.__name__ = f"{route.method.lower()}_{route.path}"
    return handle
