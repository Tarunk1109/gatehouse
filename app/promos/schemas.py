"""Promo code bodies (Addendum B).

PATCH defaults are not validated, so an omitted field stays None while an
explicit `null` for `active` fails strict validation (400); `max_redemptions`
and `ends_at` accept null (unlimited, no end). `model_fields_set` says what was sent.
"""
from typing import Annotated

from pydantic import Field

from app.core.validation import StrictModel, text

BIGINT_MAX = 2**63 - 1  # the storage range (migration 011); larger values are 400
MaxRedemptions = Annotated[int, Field(ge=1, le=BIGINT_MAX)]
UtcTime = text(1, 64)


class PromoCreateBody(StrictModel):
    code: text(1, 64)
    discount_type: text(1, 16)
    discount_value: int
    max_redemptions: MaxRedemptions | None = None
    # No count cap: the request body cap bounds the list.
    ticket_type_ids: list[text(1, 64)] = []
    starts_at: UtcTime | None = None
    ends_at: UtcTime | None = None
    active: bool = True


class PromoPatchBody(StrictModel):
    max_redemptions: MaxRedemptions | None = None
    ends_at: UtcTime | None = None
    active: bool = None
