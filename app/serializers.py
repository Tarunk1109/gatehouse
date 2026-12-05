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
        "cover_url": cover_url(row["id"], bool(row.get("has_cover"))),
        "created_at": fmt(row["created_at"]),
    }


def ticket_type(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "event_id": str(row["event_id"]),
        "name": row["name"],
        "price_cents": int(row["price_cents"]),
        "quantity": int(row["quantity"]),
        "max_per_order": int(row["max_per_order"]),
        "sales_start": fmt(row["sales_start"]),
        "sales_end": fmt(row["sales_end"]),
        "remaining": int(row["quantity"] - row["sold_count"] - row["held_count"]),
        "created_at": fmt(row["created_at"]),
    }


def event_detail(event_row: dict, tt_rows: list[dict]) -> dict:
    return {"event": event(event_row), "ticket_types": [ticket_type(t) for t in tt_rows]}
