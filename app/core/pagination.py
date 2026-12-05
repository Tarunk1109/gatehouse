"""Keyset pagination on (scope, seq).

The cursor encodes only a position (the last seq returned). The tenant filter
always comes from the auth context, never from the cursor.
"""
import base64
import binascii
import json
import re

from app.core.errors import validation

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
_DIGITS = re.compile(r"^[0-9]+$")
_CURSOR_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def encode_cursor(seq: int) -> str:
    raw = json.dumps([int(seq)], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode_cursor(cursor: str) -> int:
    if not _CURSOR_RE.match(cursor):
        raise validation("cursor: invalid cursor")
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        value = json.loads(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise validation("cursor: invalid cursor") from None
    if (
        not isinstance(value, list) or len(value) != 1
        or type(value[0]) is not int or value[0] < 1
        or encode_cursor(value[0]) != cursor  # canonical form only
    ):
        raise validation("cursor: invalid cursor")
    return value[0]


def parse_limit(raw: str | None) -> int:
    if raw is None:
        return DEFAULT_LIMIT
    raw = raw.strip()
    if not _DIGITS.match(raw):
        raise validation("limit: must be an integer from 1 to 100")
    if len(raw) > 6:
        return MAX_LIMIT
    value = int(raw)
    if value < 1:
        raise validation("limit: must be an integer from 1 to 100")
    return min(value, MAX_LIMIT)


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
