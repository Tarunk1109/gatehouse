"""Order and payment bodies."""
from typing import Annotated, Any

from pydantic import AfterValidator, Field

from app.core.http import JSON_MAX_BYTES
from app.core.validation import StrictModel, text

MAX_LINES = 100


# One above the largest max_per_order a ticket type can have: any quantity at or above
# it exceeds every limit, so larger values are clamped to it (DECISIONS 146).
QUANTITY_CEILING = 1_001


class OrderLine(StrictModel):
    ticket_type_id: text(1, 64)
    # No upper bound: the merged max_per_order check gives the specific 400.
    quantity: Annotated[int, Field(ge=1), AfterValidator(lambda q: min(q, QUANTITY_CEILING))] = None
    seats: Annotated[list[text(1, 10)], Field(min_length=1)] = None


class OrderCreateBody(StrictModel):
    items: Annotated[list[OrderLine], Field(min_length=1, max_length=MAX_LINES)]
    # Any string within the body cap: one that can't be a code is 400 invalid_promo_code
    # (DECISIONS 99).
    promo_code: text(0, JSON_MAX_BYTES) | None = None


class PayBody(StrictModel):
    # Any JSON value: anything but the two test card strings is 400 invalid_card.
    card_number: Any
