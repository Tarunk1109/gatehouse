"""Per-ticket pricing (Addendum B). Pure functions, no database.

Every ticket of an order item costs the same, so prices are computed per unit:
- discount: floor(price * value / 100) for a percent code, min(value, price) for
  an amount code; only for ticket types the code applies to. Fees are never discounted.
- tax: (price_paid + fee) * tax_rate_bps / 10,000, to the nearest cent, halves up.
"""


def tax(base_cents: int, tax_rate_bps: int) -> int:
    """Nearest cent, halves rounded up (all values are non-negative integers)."""
    return (base_cents * tax_rate_bps + 5_000) // 10_000


def discount(price_cents: int, promo: dict | None) -> int:
    """promo: {discount_type, discount_value} for an eligible ticket type, or None."""
    if promo is None:
        return 0
    if promo["discount_type"] == "percent":
        return price_cents * promo["discount_value"] // 100
    return min(promo["discount_value"], price_cents)


def unit(price_cents: int, fee_cents: int, tax_rate_bps: int, promo: dict | None = None) -> dict:
    """Per-ticket values of one order item."""
    disc = discount(price_cents, promo)
    paid = price_cents - disc
    return {
        "unit_price_cents": price_cents,
        "unit_discount_cents": disc,
        "unit_fee_cents": fee_cents,
        "unit_tax_cents": tax(paid + fee_cents, tax_rate_bps),
    }


def unit_total(u: dict) -> int:
    return u["unit_price_cents"] - u["unit_discount_cents"] + u["unit_fee_cents"] + u["unit_tax_cents"]


def totals(units: dict[str, dict], lines: dict[str, int]) -> dict:
    """Order totals from {tt_id: unit values} and {tt_id: quantity}."""
    out = {"subtotal_cents": 0, "discount_cents": 0, "fees_cents": 0, "tax_cents": 0}
    for tt_id, qty in lines.items():
        u = units[tt_id]
        out["subtotal_cents"] += qty * u["unit_price_cents"]
        out["discount_cents"] += qty * u["unit_discount_cents"]
        out["fees_cents"] += qty * u["unit_fee_cents"]
        out["tax_cents"] += qty * u["unit_tax_cents"]
    out["total_cents"] = (out["subtotal_cents"] - out["discount_cents"] + out["fees_cents"]
                          + out["tax_cents"])
    return out
