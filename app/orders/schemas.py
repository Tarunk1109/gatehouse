"""Order and payment bodies."""
from typing import Annotated, Any

from pydantic import Field

from app.core.http import JSON_MAX_BYTES
from app.core.validation import StrictModel, text

MAX_LINES = 100


class OrderLine(StrictModel):
    ticket_type_id: text(1, 64)
    # Bounded only for sanity; the merged max_per_order check gives the specific 400.
    quantity: Annotated[int, Field(ge=1, le=1_000_000)] = None
    seats: Annotated[list[text(1, 10)], Field(min_length=1, max_length=1000)] = None


class OrderCreateBody(StrictModel):
    items: Annotated[list[OrderLine], Field(min_length=1, max_length=MAX_LINES)]
    # Any string within the body cap: one that can't be a code is 400 invalid_promo_code
    # (DECISIONS 99).
    promo_code: text(0, JSON_MAX_BYTES) | None = None


class PayBody(StrictModel):
    # Any JSON value: anything but the two test card strings is 400 invalid_card.
    card_number: Any
