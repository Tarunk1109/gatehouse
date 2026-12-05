"""Promo code bodies (Addendum B).

PATCH defaults are not validated, so an omitted field stays None while an
explicit `null` for `active` fails strict validation (400); `max_redemptions`
and `ends_at` accept null (unlimited, no end). `model_fields_set` says what was sent.
"""
from typing import Annotated

from pydantic import Field

from app.core.validation import StrictModel, text

MaxRedemptions = Annotated[int, Field(ge=1, le=1_000_000_000)]
UtcTime = text(1, 64)


class PromoCreateBody(StrictModel):
    code: text(1, 64)
    discount_type: text(1, 16)
    discount_value: int
    max_redemptions: MaxRedemptions | None = None
    ticket_type_ids: Annotated[list[text(1, 64)], Field(max_length=100)] = []
    starts_at: UtcTime | None = None
    ends_at: UtcTime | None = None
    active: bool = True


class PromoPatchBody(StrictModel):
    max_redemptions: MaxRedemptions | None = None
    ends_at: UtcTime | None = None
    active: bool = None
