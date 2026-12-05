"""Transfer body."""
from app.core.validation import Email, StrictModel


class TransferBody(StrictModel):
    to_email: Email  # trimmed and lowercased
