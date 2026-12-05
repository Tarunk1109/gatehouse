"""Orgs and memberships. Member changes lock the org row first (T11)."""
from sqlalchemy.engine import Connection

from app.core.db import execute, one, scalar
from app.core.errors import conflict, forbidden, not_found

OWNER = "owner"


def create_org(db: Connection, user_id, name: str, slug: str) -> dict:
    org = one(
        db,
        "INSERT INTO organizations (name, slug) VALUES (:n, :s)"
        " ON CONFLICT (slug) DO NOTHING"
        " RETURNING id, seq, name, slug, created_at",
        n=name, s=slug,
    )
    if org is None:
        raise conflict("slug_taken")
    execute(
        db,
        "INSERT INTO memberships (org_id, user_id, role) VALUES (:o, :u, 'owner')",
        o=org["id"], u=user_id,
    )
    return org


def load_member(db: Connection, org_id, user_id) -> dict | None:
    """A member of this org with their user fields, or None."""
    return one(
        db,
        "SELECT u.id, u.email, u.name, u.created_at, m.role"
        " FROM memberships m JOIN users u ON u.id = m.user_id"
        " WHERE m.org_id = :o AND m.user_id = :u",
        o=org_id, u=user_id,
    )


def add_member(db: Connection, org_id, user_row: dict, role: str) -> dict:
    added = one(
        db,
        "INSERT INTO memberships (org_id, user_id, role) VALUES (:o, :u, :r)"
        " ON CONFLICT (org_id, user_id) DO NOTHING RETURNING role",
        o=org_id, u=user_row["id"], r=role,
    )
    if added is None:
        raise conflict("already_member")
    return {**user_row, "role": added["role"]}


def _lock_for_change(db: Connection, org_id, target_id) -> tuple[dict, int]:
    """Lock the org, then re-read the target and count owners under that lock."""
    one(db, "SELECT id FROM organizations WHERE id = :o FOR NO KEY UPDATE", o=org_id)
    target = load_member(db, org_id, target_id)
    if target is None:
        raise not_found()  # removed by a concurrent request
    owners = scalar(
        db, "SELECT count(*) FROM memberships WHERE org_id = :o AND role = 'owner'", o=org_id
    )
    return target, owners


def _require_still_owner(db: Connection, org_id, actor_id) -> None:
    role = scalar(
        db, "SELECT role FROM memberships WHERE org_id = :o AND user_id = :u", o=org_id, u=actor_id
    )
    if role != OWNER:
        raise forbidden()


def change_role(db: Connection, org_id, actor_id, target_id, role: str) -> dict:
    target, owners = _lock_for_change(db, org_id, target_id)
    if target["role"] == OWNER and role != OWNER and owners <= 1:
        raise conflict("last_owner")
    # The actor may have been demoted by a concurrent request since the 403 check.
    _require_still_owner(db, org_id, actor_id)
    if target["role"] != role:
        execute(
            db,
            "UPDATE memberships SET role = :r WHERE org_id = :o AND user_id = :u",
            r=role, o=org_id, u=target_id,
        )
    return {**target, "role": role}


def remove_member(db: Connection, org_id, actor_id, target_id) -> None:
    target, owners = _lock_for_change(db, org_id, target_id)
    if target["role"] == OWNER and owners <= 1:
        raise conflict("last_owner")
    _require_still_owner(db, org_id, actor_id)
    # Team memberships go with it (FK ON DELETE CASCADE, Addendum A). Lead webhooks stay.
    execute(db, "DELETE FROM memberships WHERE org_id = :o AND user_id = :u", o=org_id, u=target_id)
