"""emit(): the only way webhooks are created.

Runs inside the business transaction and inserts one delivery row per
subscribed webhook, all sharing one payload id. The action and its deliveries
commit or roll back together, so each action yields exactly one logical
delivery per webhook. HTTP delivery happens later in the worker.

Addendum A: a webhook created by a lead (`lead_user_id` set) only receives
events for events that lead leads at the moment the event fires, judged by the
event's current team and the lead's current lead memberships (the same
`team_subtree` definition as app/core/visibility.py). Org-wide webhooks
(`lead_user_id` NULL, created by an owner) receive everything.
"""
import json
import uuid

from sqlalchemy.engine import Connection

from app.core.db import execute, scalar
from app.core.timeutil import fmt

EVENT_TYPES = frozenset({
    "order.paid", "order.refunded", "ticket.checked_in", "waitlist.promoted", "event.cancelled",
    "ticket.transferred",  # Addendum B (PB3); merge item for P4
})


def emit(db: Connection, org_id, type_: str, data: dict, *, event_id) -> None:
    """event_id: the Gatehouse event the action belongs to (required, DECISIONS P-5)."""
    if type_ not in EVENT_TYPES:
        raise ValueError("unknown webhook event type")
    subscribed = scalar(
        db,
        "SELECT EXISTS (SELECT 1 FROM webhooks WHERE org_id = :org AND :t = ANY(event_types))",
        org=org_id, t=type_,
    )
    if not subscribed:
        return
    delivery_event_id = uuid.uuid4()
    payload = {
        "id": str(delivery_event_id),
        "type": type_,
        "created_at": fmt(scalar(db, "SELECT now()")),
        "data": data,
    }
    execute(
        db,
        "INSERT INTO webhook_deliveries (event_id, webhook_id, org_id, type, payload)"
        " SELECT :did, w.id, w.org_id, :t, CAST(:p AS jsonb)"
        " FROM webhooks w WHERE w.org_id = :org AND :t = ANY(w.event_types)"
        " AND (w.lead_user_id IS NULL OR EXISTS ("
        "   SELECT 1 FROM events e WHERE e.id = :ev AND e.org_id = w.org_id"
        "   AND e.team_id IN (SELECT team_subtree(ARRAY("
        "     SELECT tm.team_id FROM team_memberships tm WHERE tm.org_id = w.org_id"
        "     AND tm.user_id = w.lead_user_id AND tm.role = 'lead')))))",
        did=delivery_event_id, t=type_, p=json.dumps(payload, separators=(",", ":")),
        org=org_id, ev=event_id,
    )
