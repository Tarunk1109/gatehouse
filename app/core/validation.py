"""Strict request models and safe string types.

Error messages use only pydantic's `loc` and `msg`, never `input`, so values such
as passwords and card numbers are never echoed back.
"""
import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints, ValidationError

from app.core.errors import ApiError, validation


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


def _safe(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("contains invalid characters") from None
    return value


def text(min_length: int = 0, max_length: int = 10_000, strip: bool = False):
    """A str type that rejects NUL and lone surrogates, with length bounds."""
    return Annotated[
        str,
        StringConstraints(min_length=min_length, max_length=max_length, strip_whitespace=strip),
        AfterValidator(_safe),
    ]


SafeStr = text()

_EMAIL_RE = re.compile(r"^[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+\.[^@\s\x00-\x1f\x7f]+$")
MAX_EMAIL_LENGTH = 254


def normalize_email(value: str) -> str:
    return value.strip().lower()


def _email(value: str) -> str:
    value = normalize_email(_safe(value))
    if len(value) > MAX_EMAIL_LENGTH or not _EMAIL_RE.match(value):
        raise ValueError("must be a valid email address")
    return value


Email = Annotated[str, StringConstraints(max_length=1_000), AfterValidator(_email)]


def describe(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors(include_input=False, include_url=False)[:3]:
        loc = ".".join(str(p) for p in err.get("loc", ()) if p != "__root__")
        msg = str(err.get("msg", "invalid"))[:200]
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) or "The request is invalid."


def parse_model(model: type[StrictModel], raw: bytes) -> StrictModel:
    try:
        return model.model_validate_json(raw or b"", strict=True)
    except ValidationError as exc:
        raise validation(describe(exc)) from None
    except (ValueError, RecursionError):  # pathological nesting etc.
        raise validation() from None


__all__ = [
    "ApiError", "Email", "SafeStr", "StrictModel", "describe", "normalize_email",
    "parse_model", "text",
]
