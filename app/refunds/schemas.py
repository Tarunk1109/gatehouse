"""Refund body."""
from typing import Annotated

from pydantic import Field

from app.core.validation import StrictModel, text

MAX_TICKETS = 1_000


class RefundBody(StrictModel):
    ticket_ids: Annotated[list[text(1, 64)], Field(min_length=1, max_length=MAX_TICKETS)]
