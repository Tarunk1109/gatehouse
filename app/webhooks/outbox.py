"""emit(): the only way webhooks are created.

Runs inside the business transaction and inserts one delivery row per
subscribed webhook, all sharing one payload id. The action and its deliveries
commit or roll back together, so each action yields exactly one logical
delivery per webhook. HTTP delivery happens later in the worker.
"""
import json
import uuid

from sqlalchemy.engine import Connection

from app.core.db import execute, scalar
from app.core.timeutil import fmt

EVENT_TYPES = frozenset({
    "order.paid", "order.refunded", "ticket.checked_in", "waitlist.promoted", "event.cancelled",
})


def emit(db: Connection, org_id, type_: str, data: dict) -> None:
    if type_ not in EVENT_TYPES:
        raise ValueError("unknown webhook event type")
    subscribed = scalar(
        db,
        "SELECT EXISTS (SELECT 1 FROM webhooks WHERE org_id = :org AND :t = ANY(event_types))",
        org=org_id, t=type_,
    )
    if not subscribed:
        return
    event_id = uuid.uuid4()
    payload = {
        "id": str(event_id),
        "type": type_,
        "created_at": fmt(scalar(db, "SELECT now()")),
        "data": data,
    }
    execute(
        db,
        "INSERT INTO webhook_deliveries (event_id, webhook_id, org_id, type, payload)"
        " SELECT :eid, w.id, w.org_id, :t, CAST(:p AS jsonb)"
        " FROM webhooks w WHERE w.org_id = :org AND :t = ANY(w.event_types)",
        eid=event_id, t=type_, p=json.dumps(payload, separators=(",", ":")), org=org_id,
    )
