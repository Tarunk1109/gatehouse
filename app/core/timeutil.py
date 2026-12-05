"""Time zone, DST and timestamp formatting helpers."""
import re
from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

from app.core.errors import ApiError, validation

UTC = timezone.utc
_LOCAL_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?\Z")
_UTC_RE = re.compile(
    r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:\d{2})?\Z"
)


def fmt(dt: datetime | None) -> str | None:
    """Output format for every timestamp: YYYY-MM-DDTHH:MM:SSZ."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    # isoformat, not strftime: glibc's %Y drops leading zeros (year 999, not 0999).
    return dt.astimezone(UTC).replace(tzinfo=None, microsecond=0).isoformat() + "Z"


@lru_cache(maxsize=1)
def _zones() -> frozenset[str]:
    return frozenset(available_timezones())


def zone(name: str) -> ZoneInfo:
    if name not in _zones():
        raise validation("timezone: unknown time zone")
    return ZoneInfo(name)


def parse_local(value: str, field: str) -> datetime:
    """Parse a wall-clock time with no offset. 400 on bad format."""
    if not _LOCAL_RE.match(value):
        raise validation(f"{field}: must be a local time like 2027-03-14T10:00")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise validation(f"{field}: not a valid date and time") from None


def local_to_utc(local: datetime, tz: ZoneInfo) -> datetime:
    """Convert wall-clock time in tz to UTC.

    A time inside a DST gap is 400 invalid_local_time. An ambiguous time (fall
    back) resolves to the earlier occurrence, which fold=0 gives.
    """
    try:
        aware = local.replace(tzinfo=tz, fold=0)
        utc = aware.astimezone(UTC)
        if utc.astimezone(tz).replace(tzinfo=None) != local:
            raise ApiError(400, "invalid_local_time")
    except (OverflowError, ValueError):
        raise validation("local time is out of range") from None
    return utc


def parse_utc(value: str, field: str) -> datetime:
    """Parse a UTC timestamp. Without an offset it is treated as UTC."""
    if not _UTC_RE.match(value):
        raise validation(f"{field}: must be an ISO 8601 timestamp")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except (ValueError, OverflowError):
        raise validation(f"{field}: not a valid timestamp") from None
