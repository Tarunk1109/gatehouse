"""The only place response shapes live. Append-only: add, never reshape.

Each serializer is an allowlist of fields. Nothing here ever emits password
hashes, tokens, card numbers or webhook secrets.
"""
from app.core.timeutil import fmt


def user(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "email": row["email"],
        "name": row["name"],
        "created_at": fmt(row["created_at"]),
    }


def org(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "slug": row["slug"],
        "created_at": fmt(row["created_at"]),
    }


def org_with_role(row: dict) -> dict:
    """Org list item: the flat org fields plus the caller's role."""
    return {**org(row), "role": row["role"]}


def member(row: dict) -> dict:
    """row: user columns (id, email, name, created_at) plus role."""
    return {"user": user(row), "role": row["role"]}


def cover_url(event_id, has_cover: bool) -> str | None:
    return f"/api/events/{event_id}/cover" if has_cover else None


def event(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "org_id": str(row["org_id"]),
        "title": row["title"],
        "description": row["description"],
        "timezone": row["timezone"],
        "starts_at_local": row["starts_at_local"],
        "ends_at_local": row["ends_at_local"],
        "starts_at": fmt(row["starts_at"]),
        "ends_at": fmt(row["ends_at"]),
        "status": row["status"],
        "team_id": str(row["team_id"]) if row["team_id"] is not None else None,
        "tax_rate_bps": int(row["tax_rate_bps"]),
        "cover_url": cover_url(row["id"], bool(row.get("has_cover"))),
        "created_at": fmt(row["created_at"]),
    }


def seat(row: dict) -> dict:
    return {"label": row["label"], "status": row["state"]}


def ticket_type(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "event_id": str(row["event_id"]),
        "name": row["name"],
        "price_cents": int(row["price_cents"]),
        "fee_cents": int(row["fee_cents"]),
        "quantity": int(row["quantity"]),
        "seated": row["seated"],
        "max_per_order": int(row["max_per_order"]),
        "sales_start": fmt(row["sales_start"]),
        "sales_end": fmt(row["sales_end"]),
        "remaining": int(row["quantity"] - row["sold_count"] - row["held_count"]),
        "created_at": fmt(row["created_at"]),
    }


def event_detail(event_row: dict, tt_rows: list[dict]) -> dict:
    return {"event": event(event_row), "ticket_types": [ticket_type(t) for t in tt_rows]}


def order_item(row: dict) -> dict:
    return {
        "seats": row["seats"],
        "ticket_type_id": str(row["ticket_type_id"]),
        "quantity": int(row["quantity"]),
        "unit_price_cents": int(row["unit_price_cents"]),
        "unit_discount_cents": int(row["unit_discount_cents"]),
        "unit_fee_cents": int(row["unit_fee_cents"]),
        "unit_tax_cents": int(row["unit_tax_cents"]),
    }


def order(row: dict, items: list[dict]) -> dict:
    """row: an orders row; items: its order_items rows in ticket type creation order."""
    return {
        "id": str(row["id"]),
        "event_id": str(row["event_id"]),
        "user_id": str(row["user_id"]),
        "status": row["status"],
        "items": [order_item(i) for i in items],
        "subtotal_cents": int(row["subtotal_cents"]),
        "discount_cents": int(row["discount_cents"]),
        "fees_cents": int(row["fees_cents"]),
        "tax_cents": int(row["tax_cents"]),
        "total_cents": int(row["total_cents"]),
        "expires_at": fmt(row["expires_at"]),
        "paid_at": fmt(row["paid_at"]),
        "card_last4": row["card_last4"],
        "promo_code": row["promo_code"],
        "created_at": fmt(row["created_at"]),
    }


def ticket(row: dict) -> dict:
    """Includes `code`: only for the buyer, the holder and org members. Never in webhooks."""
    return {
        "id": str(row["id"]),
        "order_id": str(row["order_id"]) if row["order_id"] is not None else None,
        "event_id": str(row["event_id"]),
        "ticket_type_id": str(row["ticket_type_id"]),
        "holder_email": row["holder_email"],
        "holder_name": row["holder_name"],
        "code": row["code"],
        "price_cents": int(row["price_cents"]),
        "price_paid_cents": int(row["price_cents"]),
        "fee_cents": int(row["fee_cents"]),
        "tax_cents": int(row["tax_cents"]),
        "refunded_cents": int(row["refunded_cents"]) if row["refunded_cents"] is not None else None,
        "transfer_count": int(row["transfer_count"]),
        "seat": row["seat_label"],
        "status": row["status"],
        "checked_in_at": fmt(row["checked_in_at"]),
        "created_at": fmt(row["created_at"]),
    }


def ticket_for_viewer(row: dict, viewer_email: str | None) -> dict:
    """A buyer sees every ticket of their order, but not the code of a ticket someone
    else now holds (Addendum B). viewer_email None: org member view, every code."""
    t = ticket(row)
    if viewer_email is not None and row["holder_email"] != viewer_email:
        del t["code"]
    return t


def order_with_tickets(row: dict, items: list[dict], ticket_rows: list[dict],
                       viewer_email: str | None) -> dict:
    """/me/orders list item: the order object plus its tickets (DECISIONS 111)."""
    return {**order(row, items), "tickets": [ticket_for_viewer(t, viewer_email) for t in ticket_rows]}


def order_detail(order_row: dict, items: list[dict], ticket_rows: list[dict]) -> dict:
    return {"order": order(order_row, items), "tickets": [ticket(t) for t in ticket_rows]}


def team(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "org_id": str(row["org_id"]),
        "name": row["name"],
        "parent_team_id": str(row["parent_team_id"]) if row["parent_team_id"] is not None else None,
        "created_at": fmt(row["created_at"]),
    }


def team_member(row: dict) -> dict:
    """row: user columns (id, email, name, created_at) plus the team role."""
    return {"user": user(row), "role": row["role"]}


def team_membership(team_id, row: dict) -> dict:
    """Response to adding a team member."""
    return {"team_id": str(team_id), "user": user(row), "role": row["role"]}


def webhook(row):
    return {'id':str(row['id']), 'url':row['url'], 'events':row['event_types'], 'created_at':fmt(row['created_at'])}


def webhook_attempt(row):
    return {'id':str(row['id']), 'status_code':row['status_code'], 'created_at':fmt(row['created_at'])}


def import_result(imported, errors):
    return {'imported':imported,'errors':errors}


def cover_result(event_id):
    return {'cover_url':cover_url(event_id,True)}


def attendee_csv(row):
    return [str(row['id']),row['holder_email'],row['holder_name'],row['ticket_type_name'],row['seat_label'],row['status'],fmt(row['checked_in_at'])]
def ticket_webhook(row: dict) -> dict:
    """Ticket for webhook payloads: never includes `code`."""
    return {k: v for k, v in ticket(row).items() if k != "code"}


def refund(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "order_id": str(row["order_id"]),
        "amount_cents": int(row["amount_cents"]),
        "ticket_ids": [str(t) for t in row["ticket_ids"]],
        "created_at": fmt(row["created_at"]),
    }


def ledger_entry(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "order_id": str(row["order_id"]),
        "event_id": str(row["event_id"]),
        "refund_id": str(row["refund_id"]) if row["refund_id"] is not None else None,
        "type": row["type"],
        "amount_cents": int(row["amount_cents"]),
        "created_at": fmt(row["created_at"]),
    }


def ledger_summary(gross_cents: int, refunded_cents: int, fees_cents: int = 0,
                   tax_cents: int = 0) -> dict:
    """fees_cents / tax_cents: charged and not refunded (Addendum B)."""
    return {
        "gross_cents": int(gross_cents),
        "refunded_cents": int(refunded_cents),
        "net_cents": int(gross_cents) - int(refunded_cents),
        "fees_cents": int(fees_cents),
        "tax_cents": int(tax_cents),
    }


def promo_code(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "event_id": str(row["event_id"]),
        "code": row["code"],
        "discount_type": row["discount_type"],
        "discount_value": int(row["discount_value"]),
        "max_redemptions": int(row["max_redemptions"]) if row["max_redemptions"] is not None else None,
        "redemptions": int(row["redemptions"]),
        "ticket_type_ids": [str(t) for t in row["ticket_type_ids"]],
        "starts_at": fmt(row["starts_at"]),
        "ends_at": fmt(row["ends_at"]),
        "active": bool(row["active"]),
        "created_at": fmt(row["created_at"]),
    }


def waitlist_position(position: int) -> dict:
    return {"position": int(position)}
