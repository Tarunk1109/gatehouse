"""Team visibility (Addendum A): the one place that decides what a member can see.

Words (addendum): a team's subtree is the team plus its descendants. A user
*covers* an event if it has no team or its team is in the subtree of a team the
user belongs to. A user *leads* an event if its team is in the subtree of a team
where they are `lead`.

- Owners cover and lead everything (rule 2).
- Staff in no team cover everything and lead nothing (rule 3).
- Staff in at least one team cover only `covered` and lead only `led` (rules 4-5).

The subtree is computed by the SQL function `team_subtree` and the predicates
are the SQL functions `event_covered` / `event_led` (migrations/002_teams.sql).
Lists put the predicate in their WHERE with `**access.params()`; single
resources go through `load_event` / `load_org_order`, which return 404 when the
row is missing *or* not covered, so invisible is always 404 and visible but not
allowed is 403 (the role check runs after the load).

P3/P4 contract: docs/PLAN.md section 11.
"""
from dataclasses import dataclass

from sqlalchemy.engine import Connection

from app.core import authz
from app.core.db import one, scalar
from app.core.errors import forbidden, not_found


@dataclass(frozen=True)
class Access:
    org_id: str
    user_id: str
    role: str
    covers_all: bool
    covered: tuple[str, ...]
    leads_all: bool
    led: tuple[str, ...]

    @property
    def is_owner(self) -> bool:
        return self.role == authz.OWNER

    @property
    def is_lead(self) -> bool:
        """Holds the lead role in at least one team of this org (owners excluded)."""
        return bool(self.led)

    def params(self) -> dict:
        """Bind params for event_covered(e.team_id, :vis_all, CAST(:vis_teams AS uuid[]))
        and event_led(e.team_id, :lead_all, CAST(:lead_teams AS uuid[]))."""
        return {
            "vis_all": self.covers_all,
            "vis_teams": list(self.covered),
            "lead_all": self.leads_all,
            "lead_teams": list(self.led),
        }

    def require(self, action: str) -> None:
        """Role-level permission (authz.PERMISSIONS): 403."""
        authz.require(self.role, action)

    def leads_team(self, team_id) -> bool:
        return self.leads_all or (team_id is not None and str(team_id) in self.led)

    def covers_team(self, team_id) -> bool:
        return self.covers_all or team_id is None or str(team_id) in self.covered

    def require_lead_scope(self) -> None:
        """Ledger and webhooks: owners, or leads (scoped to what they lead). Else 403."""
        if not (self.is_owner or self.is_lead):
            raise forbidden()

    def require_leads(self, row: dict) -> None:
        """Refunds and event team moves: the row (from load_event / load_org_order) must be led."""
        if not (self.leads_all or row["led"]):
            raise forbidden()


def access_for(db: Connection, org_id, user_id, role: str) -> Access:
    """Access of a known member. Owners need no query; staff need exactly one."""
    org_id, user_id = str(org_id), str(user_id)
    if role == authz.OWNER:
        return Access(org_id, user_id, role, True, (), True, ())
    row = one(
        db,
        "SELECT EXISTS (SELECT 1 FROM team_memberships"
        "               WHERE org_id = :org AND user_id = :u) AS in_team,"
        " ARRAY(SELECT team_subtree(ARRAY(SELECT team_id FROM team_memberships"
        "        WHERE org_id = :org AND user_id = :u))) AS covered,"
        " ARRAY(SELECT team_subtree(ARRAY(SELECT team_id FROM team_memberships"
        "        WHERE org_id = :org AND user_id = :u AND role = 'lead'))) AS led",
        org=org_id, u=user_id,
    )
    covered = tuple(str(t) for t in row["covered"])
    led = tuple(str(t) for t in row["led"])
    return Access(org_id, user_id, role, not row["in_team"], covered, False, led)


def load_access(ctx, path_name: str = "org_id") -> tuple[dict, Access]:
    """Org in the path (404 for non-members) and the caller's Access."""
    org, role = authz.load_org_member(ctx, path_name)
    return org, access_for(ctx.db, org["id"], ctx.user()["id"], role)


def load_event(ctx, access: Access, path_name: str = "event_id") -> dict:
    """The event in the path, scoped by org and visibility. Adds `led`. 404 otherwise."""
    event = one(
        ctx.db,
        "SELECT e.id, e.seq, e.org_id, e.team_id, e.title, e.description, e.timezone,"
        " e.starts_at_local, e.ends_at_local, e.starts_at, e.ends_at, e.status, e.tax_rate_bps, e.created_at,"
        " EXISTS (SELECT 1 FROM event_covers c WHERE c.event_id = e.id) AS has_cover,"
        " event_led(e.team_id, :lead_all, CAST(:lead_teams AS uuid[])) AS led"
        " FROM events e"
        " WHERE e.id = :id AND e.org_id = :org"
        " AND event_covered(e.team_id, :vis_all, CAST(:vis_teams AS uuid[]))",
        id=ctx.path_id(path_name), org=access.org_id, **access.params(),
    )
    if event is None:
        raise not_found()
    return event


def load_org_order(ctx, access: Access, path_name: str = "order_id") -> dict:
    """An order of this org whose event the caller covers. Adds `team_id`, `led`. 404 otherwise."""
    order = one(
        ctx.db,
        "SELECT o.id, o.seq, o.user_id, o.event_id, o.org_id, o.subtotal_cents, o.discount_cents,"
        " o.fees_cents, o.tax_cents, o.total_cents, o.status,"
        " o.expires_at, o.paid_at, o.card_last4, o.promo_code, o.created_at, e.team_id,"
        " event_led(e.team_id, :lead_all, CAST(:lead_teams AS uuid[])) AS led"
        " FROM orders o JOIN events e ON e.id = o.event_id"
        " WHERE o.id = :id AND o.org_id = :org"
        " AND event_covered(e.team_id, :vis_all, CAST(:vis_teams AS uuid[]))",
        id=ctx.path_id(path_name), org=access.org_id, **access.params(),
    )
    if order is None:
        raise not_found()
    return order


def covers_event(db: Connection, access: Access, event_id) -> bool:
    return bool(scalar(
        db,
        "SELECT event_covered(e.team_id, :vis_all, CAST(:vis_teams AS uuid[]))"
        " FROM events e WHERE e.id = :id AND e.org_id = :org",
        id=event_id, org=access.org_id, **access.params(),
    ))
