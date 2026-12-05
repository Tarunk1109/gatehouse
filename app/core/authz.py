"""Authentication, org membership loading and the permission table."""
from sqlalchemy.engine import Connection

from app.core.db import one
from app.core.errors import forbidden, not_found
from app.core.security import token_hash

OWNER = "owner"
STAFF = "staff"
_BOTH = frozenset({OWNER, STAFF})
_OWNER_ONLY = frozenset({OWNER})

# action -> roles allowed. A member without the role gets 403; non-members never
# get this far (404 at the org lookup).
PERMISSIONS: dict[str, frozenset[str]] = {
    "org.view": _BOTH,
    "members.view": _BOTH,
    "members.manage": _OWNER_ONLY,
    "events.view": _BOTH,
    "events.write": _BOTH,          # create, edit, publish events and ticket types
    "events.cancel": _OWNER_ONLY,
    "orders.view_org": _BOTH,
    "checkin": _BOTH,
    "attendees": _BOTH,             # view, import, export
    "covers.upload": _BOTH,
    "refunds.issue": _OWNER_ONLY,   # plus leads of the event: Access.require_leads
    "ledger.view": _OWNER_ONLY,     # plus leads, scoped: Access.require_lead_scope
    "webhooks.manage": _OWNER_ONLY,  # plus leads, scoped: visibility.Access.require_lead_scope
    "teams.view": _BOTH,
    "teams.admin": _OWNER_ONLY,     # root teams, team PATCH/DELETE, any membership change
}

_MAX_TOKEN_LENGTH = 256


def authenticate(db: Connection, authorization: str | None) -> tuple[dict, bytes] | None:
    """Resolve a Bearer token to (user row, token hash), or None."""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or len(token) > _MAX_TOKEN_LENGTH:
        return None
    if not token.isascii() or not token.isprintable():
        return None
    digest = token_hash(token)
    user = one(
        db,
        "SELECT u.id, u.email, u.name, u.created_at"
        " FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.token_hash = :h AND s.expires_at > now()",
        h=digest,
    )
    return (user, digest) if user is not None else None


def load_org_member(ctx, path_name: str = "org_id") -> tuple[dict, str]:
    """Load the org in the path and the caller's role. Non-member or unknown: 404."""
    user = ctx.user()
    org_id = ctx.path_id(path_name)
    row = one(
        ctx.db,
        "SELECT o.id, o.seq, o.name, o.slug, o.created_at, m.role"
        " FROM organizations o"
        " JOIN memberships m ON m.org_id = o.id AND m.user_id = :uid"
        " WHERE o.id = :org",
        org=org_id, uid=user["id"],
    )
    if row is None:
        raise not_found()
    role = row.pop("role")
    return row, role


def can(role: str | None, action: str) -> bool:
    return role in PERMISSIONS[action]


def require(role: str | None, action: str) -> None:
    if not can(role, action):
        raise forbidden()
