"""Strict request models and safe string types.

Error messages use only pydantic's `loc` and `msg`, never `input`, so values such
as passwords and card numbers are never echoed back.
"""
import json
import re
from functools import lru_cache
from typing import Annotated, get_args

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

_EMAIL_RE = re.compile(r"\A[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+\.[^@\s\x00-\x1f\x7f]+\Z")
MAX_EMAIL_LENGTH = 254


def normalize_email(value: str) -> str:
    return value.strip().lower()


def _email(value: str) -> str:
    value = normalize_email(_safe(value))
    if len(value) > MAX_EMAIL_LENGTH or not _EMAIL_RE.match(value):
        raise ValueError("must be a valid email address")
    return value


Email = Annotated[str, StringConstraints(max_length=1_000), AfterValidator(_email)]


@lru_cache(maxsize=256)
def _field_names(model: type[BaseModel]) -> frozenset[str]:
    """Every field name declared by model and the models nested in it."""
    names: set[str] = set()
    pending, seen = [model], set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        for name, field in current.model_fields.items():
            names.add(name)
            stack = [field.annotation]
            while stack:
                ann = stack.pop()
                if isinstance(ann, type) and issubclass(ann, BaseModel):
                    pending.append(ann)
                stack.extend(get_args(ann))
    return frozenset(names)


def describe(exc: ValidationError, model: type[BaseModel]) -> str:
    """Bounded message naming only declared fields; never input values or unknown keys."""
    allowed = _field_names(model)
    parts = []
    for err in exc.errors(include_input=False, include_url=False, include_context=False)[:3]:
        if err.get("type") == "extra_forbidden":
            parts.append("unexpected field")
            continue
        loc_parts = []
        for p in err.get("loc", ()):
            if isinstance(p, int) or p in allowed:
                loc_parts.append(str(p))
            else:
                loc_parts.append("?")
        loc = ".".join(loc_parts)[:100]
        msg = str(err.get("msg", "invalid"))[:200]
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(dict.fromkeys(parts)) or "The request is invalid."


_INT_DIGITS = 4300  # CPython's int/str conversion limit
_HUGE = 10 ** (_INT_DIGITS - 1)


def _clamped_int(s: str) -> int:
    if len(s.lstrip("-")) <= _INT_DIGITS:
        return int(s)
    return -_HUGE if s.startswith("-") else _HUGE


def _no_constant(_name: str):
    raise ValueError()


def _parse_big_ints(model: type[StrictModel], raw: bytes) -> StrictModel:
    """The same body through the stdlib parser, with integers too long for pydantic's
    JSON parser clamped (sign kept). Only used once pydantic called the JSON invalid."""
    try:
        obj = json.loads(raw.decode("utf-8"), parse_int=_clamped_int, parse_constant=_no_constant)
        return model.model_validate(obj, strict=True)
    except ValidationError as exc:
        raise validation(describe(exc, model)) from None
    except (ValueError, RecursionError):
        raise validation() from None


def parse_model(model: type[StrictModel], raw: bytes, *, big_ints: bool = False) -> StrictModel:
    """big_ints: an integer literal longer than pydantic accepts is still an integer
    (clamped) instead of invalid JSON."""
    try:
        return model.model_validate_json(raw or b"", strict=True)
    except ValidationError as exc:
        if big_ints and raw and all(e.get("type") == "json_invalid" for e in exc.errors()):
            return _parse_big_ints(model, raw)
        raise validation(describe(exc, model)) from None
    except (ValueError, RecursionError):  # pathological nesting etc.
        raise validation() from None


__all__ = [
    "ApiError", "Email", "SafeStr", "StrictModel", "describe", "normalize_email",
    "parse_model", "text",
]
