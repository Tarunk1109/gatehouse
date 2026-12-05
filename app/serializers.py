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
