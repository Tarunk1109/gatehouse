"""Check-in body."""
from app.core.validation import StrictModel, text


class CheckInBody(StrictModel):
    code: text(1, 200)
