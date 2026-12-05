"""Event and ticket type bodies.

`team_id` (Addendum A) is a plain string or null: a malformed or unknown id is
looked up and becomes 404; null means no team.

PATCH models default every field to None without validating the default, so an
omitted field stays None while an explicit `null` fails strict validation (400).
`model_fields_set` tells which fields were sent. Ticket type sales bounds are the
exception: there `null` is allowed and clears the bound.
"""
from typing import Annotated

from pydantic import Field, model_validator
import re

from app.core.validation import StrictModel, text

Title = text(1, 200, strip=True)
Description = text(0, 10_000)
TimeZone = text(1, 64)
LocalTime = text(1, 32)
UtcTime = text(1, 64)
TeamRef = text(0, 200)
Price = Annotated[int, Field(ge=0, le=100_000_000)]
Quantity = Annotated[int, Field(ge=1, le=1_000_000)]
MaxPerOrder = Annotated[int, Field(ge=1, le=1_000)]
Fee = Annotated[int, Field(ge=0, le=100_000_000)]
TaxRate = Annotated[int, Field(ge=0, le=2_500)]


class EventCreateBody(StrictModel):
    title: Title
    description: Description = ""
    timezone: TimeZone
    starts_at_local: LocalTime
    ends_at_local: LocalTime
    team_id: TeamRef | None = None
    tax_rate_bps: TaxRate = 0


class EventPatchBody(StrictModel):
    title: Title = None
    description: Description = None
    timezone: TimeZone = None
    starts_at_local: LocalTime = None
    ends_at_local: LocalTime = None
    team_id: TeamRef | None = None
    tax_rate_bps: TaxRate = None


class TicketTypeCreateBody(StrictModel):
    name: text(1, 200, strip=True)
    price_cents: Price
    quantity: Quantity = None
    seats: Annotated[list[text(1, 10)], Field(min_length=1, max_length=5000)] = None

    max_per_order: MaxPerOrder = 10
    sales_start: UtcTime | None = None
    sales_end: UtcTime | None = None
    fee_cents: Fee = 0

    @model_validator(mode="after")
    def seat_capacity(self):
        if ("seats" in self.model_fields_set) == ("quantity" in self.model_fields_set):
            raise ValueError("send exactly one of seats and quantity")
        if self.seats is not None:
            if any(re.fullmatch(r"[A-Za-z0-9-]{1,10}", s) is None for s in self.seats):
                raise ValueError("invalid seat label")
            if len({s.upper() for s in self.seats}) != len(self.seats):
                raise ValueError("duplicate seat label")
        return self


class TicketTypePatchBody(StrictModel):
    name: text(1, 200, strip=True) = None
    price_cents: Price = None
    quantity: Quantity = None
    max_per_order: MaxPerOrder = None
    sales_start: UtcTime | None = None
    sales_end: UtcTime | None = None
    fee_cents: Fee = None
