"""Ledger. Pipeline: auth (401) > org (404) > owner or lead (403) > page (400).

Owners see the whole org. A lead sees only entries whose order's event it
leads now (Addendum A), and `summary` uses the same filter, whatever the page.
"""
from app import serializers
from app.core import visibility
from app.core.db import all_rows, one
from app.core.http import Route, ok


def get_ledger(ctx):
    org, access = visibility.load_access(ctx)
    access.require_lead_scope()
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        "SELECT l.id, l.seq, l.order_id, o.event_id, l.refund_id, l.type, l.amount_cents,"
        " l.created_at"
        " FROM ledger_entries l JOIN orders o ON o.id = l.order_id"
        " JOIN events e ON e.id = o.event_id"
        " WHERE l.org_id = :org AND l.seq > :after"
        " AND event_led(e.team_id, :lead_all, CAST(:lead_teams AS uuid[]))"
        " ORDER BY l.seq LIMIT :lim",
        org=org["id"], after=page.after, lim=page.fetch, **access.params(),
    )
    # One payment entry per paid order and one refund entry per refund, so fees and tax
    # charged come from the paid orders and the parts paid back from the refunds.
    totals = one(
        ctx.db,
        "SELECT coalesce(sum(l.amount_cents) FILTER (WHERE l.type = 'payment'), 0) AS gross,"
        " coalesce(sum(l.amount_cents) FILTER (WHERE l.type = 'refund'), 0) AS refunded,"
        " coalesce(sum(o.fees_cents) FILTER (WHERE l.type = 'payment'), 0)"
        "   - coalesce(sum(r.fee_cents) FILTER (WHERE l.type = 'refund'), 0) AS fees,"
        " coalesce(sum(o.tax_cents) FILTER (WHERE l.type = 'payment'), 0)"
        "   - coalesce(sum(r.tax_cents) FILTER (WHERE l.type = 'refund'), 0) AS tax"
        " FROM ledger_entries l JOIN orders o ON o.id = l.order_id"
        " JOIN events e ON e.id = o.event_id"
        " LEFT JOIN refunds r ON r.id = l.refund_id"
        " WHERE l.org_id = :org"
        " AND event_led(e.team_id, :lead_all, CAST(:lead_teams AS uuid[]))",
        org=org["id"], **access.params(),
    )
    body = page.result(rows, serializers.ledger_entry)
    body["summary"] = serializers.ledger_summary(totals["gross"], totals["refunded"],
                                                 totals["fees"], totals["tax"])
    return ok(body)


ROUTES = [
    Route("GET", "/orgs/{org_id}/ledger", get_ledger),
]
