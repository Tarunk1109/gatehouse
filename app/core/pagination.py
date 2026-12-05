"""Keyset pagination on (scope, seq).

The cursor encodes only a position (the last seq returned). The tenant filter
always comes from the auth context, never from the cursor.
"""
import base64
import binascii
import hashlib
import hmac
import json
import re

from app.core.errors import validation
from app.settings import settings

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_SEQ = 2**63 - 1
_DIGITS = re.compile(r"\A[0-9]+\Z")
# payload "." signature, both unpadded base64url. The signature is a truncated
# HMAC-SHA256 under a persistent server secret, so only issued cursors decode.
_CURSOR_RE = re.compile(r"\A([A-Za-z0-9_-]{1,40})\.([A-Za-z0-9_-]{22})\Z")
_SIG_BYTES = 16


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _sign(payload: str) -> str:
    mac = hmac.new(settings.cursor_secret, b"cursor|" + payload.encode(), hashlib.sha256)
    return _b64(mac.digest()[:_SIG_BYTES])


def encode_cursor(seq: int) -> str:
    payload = _b64(json.dumps([int(seq)], separators=(",", ":")).encode())
    return f"{payload}.{_sign(payload)}"


def decode_cursor(cursor: str) -> int:
    match = _CURSOR_RE.match(cursor)
    if match is None or not hmac.compare_digest(_sign(match.group(1)), match.group(2)):
        raise validation("cursor: invalid cursor")
    payload = match.group(1)
    try:
        value = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise validation("cursor: invalid cursor") from None
    if (
        not isinstance(value, list) or len(value) != 1
        or type(value[0]) is not int or not 1 <= value[0] <= MAX_SEQ
    ):
        raise validation("cursor: invalid cursor")
    return value[0]


def parse_limit(raw: str | None) -> int:
    if raw is None:
        return DEFAULT_LIMIT
    raw = raw.strip()
    if not _DIGITS.match(raw):
        raise validation("limit: must be an integer from 1 to 100")
    digits = raw.lstrip("0")
    if not digits:  # zero, however it is padded
        raise validation("limit: must be an integer from 1 to 100")
    if len(digits) > 3:
        return MAX_LIMIT
    return min(int(digits), MAX_LIMIT)


class Page:
    """Parsed ?limit= and ?cursor=. `after` is the last seq seen (0 = start)."""

    __slots__ = ("limit", "after")

    def __init__(self, limit: int, after: int):
        self.limit = limit
        self.after = after

    @property
    def fetch(self) -> int:
        return self.limit + 1

    def result(self, rows: list[dict], serialize) -> dict:
        """rows must be ordered by seq asc and fetched with LIMIT self.fetch."""
        has_more = len(rows) > self.limit
        rows = rows[: self.limit]
        return {
            "items": [serialize(r) for r in rows],
            "next_cursor": encode_cursor(rows[-1]["seq"]) if has_more and rows else None,
        }


def parse_page(query) -> Page:
    limit = parse_limit(query.get("limit"))
    cursor = query.get("cursor")
    after = decode_cursor(cursor) if cursor is not None else 0
    return Page(limit, after)
