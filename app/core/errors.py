"""ApiError and the registry of every error code the API may return."""

CODES: dict[int, frozenset[str]] = {
    400: frozenset({
        "validation_error", "invalid_local_time", "invalid_card",
        "max_per_order_exceeded", "unsupported_media_type",
        "team_too_deep", "team_cycle",
        "invalid_promo_code",
    }),
    401: frozenset({"unauthenticated"}),
    402: frozenset({"payment_declined"}),
    403: frozenset({"forbidden"}),
    404: frozenset({"not_found"}),
    409: frozenset({
        "email_taken", "slug_taken", "already_member", "last_owner", "no_ticket_types",
        "event_cancelled", "quantity_below_sold", "sold_out", "sales_closed",
        "idempotency_conflict", "invalid_order_state", "already_refunded",
        "ticket_checked_in", "not_sold_out", "already_on_waitlist",
        "already_checked_in", "ticket_void",
        "team_not_empty",
        "promo_code_taken", "promo_code_exhausted", "promo_code_already_used",
        "max_redemptions_below_used", "seat_unavailable", "transfer_closed",
        "transfer_limit_reached",
    }),
    413: frozenset({"payload_too_large"}),
    429: frozenset({"rate_limited"}),
    # Not in the spec's table: the generic body for an unexpected server error.
    500: frozenset({"internal_error"}),
}

DEFAULT_MESSAGES: dict[str, str] = {
    "validation_error": "The request is invalid.",
    "invalid_local_time": "That local time does not exist in this time zone.",
    "invalid_card": "The card number is not valid.",
    "max_per_order_exceeded": "Quantity exceeds the maximum per order for a ticket type.",
    "unsupported_media_type": "Only PNG and JPEG images are accepted.",
    "unauthenticated": "Authentication is required.",
    "payment_declined": "The payment was declined.",
    "forbidden": "You are not allowed to perform this action.",
    "not_found": "Resource not found.",
    "email_taken": "That email is already registered.",
    "slug_taken": "That slug is already taken.",
    "already_member": "That user is already a member.",
    "last_owner": "An organization must keep at least one owner.",
    "no_ticket_types": "An event needs at least one ticket type to be published.",
    "event_cancelled": "The event is cancelled.",
    "quantity_below_sold": "Quantity cannot go below tickets sold or held.",
    "sold_out": "Not enough tickets remaining.",
    "sales_closed": "Sales are closed for this ticket type.",
    "idempotency_conflict": "This idempotency key was used with a different request.",
    "invalid_order_state": "The order is not in a state that allows this action.",
    "already_refunded": "A ticket has already been refunded.",
    "ticket_checked_in": "A ticket has already been checked in.",
    "not_sold_out": "The ticket type is not sold out.",
    "already_on_waitlist": "You are already on the waitlist.",
    "already_checked_in": "The ticket is already checked in.",
    "ticket_void": "The ticket is void.",
    "team_too_deep": "Teams can be nested at most 5 levels deep.",
    "team_cycle": "A team cannot be placed under itself or one of its descendants.",
    "team_not_empty": "The team still has child teams or events.",
    "invalid_promo_code": "The promo code is not valid for this order.",
    "promo_code_taken": "That promo code already exists for this event.",
    "promo_code_exhausted": "The promo code has reached its maximum number of redemptions.",
    "promo_code_already_used": "You have already used this promo code.",
    "max_redemptions_below_used": "max_redemptions cannot go below the redemptions already used.",
    "seat_unavailable": "A requested seat is not available.",
    "transfer_closed": "Transfers are closed for this event.",
    "transfer_limit_reached": "This ticket cannot be transferred again.",
    "payload_too_large": "The request is too large.",
    "rate_limited": "Too many attempts. Try again later.",
    "internal_error": "Internal server error.",
}


class ApiError(Exception):
    """Raise to roll back and respond. Return it from a handler to commit first."""

    def __init__(self, status: int, code: str, message: str | None = None):
        if code not in CODES.get(status, ()):
            raise ValueError(f"unregistered error code {status}/{code}")
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message or DEFAULT_MESSAGES[code]

    def body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


def unauthenticated() -> ApiError:
    return ApiError(401, "unauthenticated")


def not_found() -> ApiError:
    return ApiError(404, "not_found")


def forbidden() -> ApiError:
    return ApiError(403, "forbidden")


def validation(message: str | None = None) -> ApiError:
    return ApiError(400, "validation_error", message)


def conflict(code: str, message: str | None = None) -> ApiError:
    return ApiError(409, code, message)


def too_large() -> ApiError:
    return ApiError(413, "payload_too_large")
