"""Teams and team memberships (Addendum A).

Every tree or membership change locks the org row FOR NO KEY UPDATE first
(CLAUDE.md rule 5), then re-reads the actor's role and Access, the teams it
touches, and only then checks rights, cycle, depth and emptiness. All tree
changes in one org are therefore serialized: two concurrent moves cannot form a
cycle or push a team past depth 5.
"""
import uuid

from sqlalchemy.engine import Connection

from app.core.db import all_rows, execute, one, scalar
from app.core.errors import ApiError, conflict, forbidden, not_found, validation
from app.core.visibility import Access, access_for
from app.orgs import service as orgs
from app.teams.schemas import TEAM_ROLES

MAX_DEPTH = 5


def body_id(raw: str) -> str:
    """An id sent in a body. Malformed is 404: it cannot name a resource of this org."""
    try:
        return str(uuid.UUID(raw))
    except (ValueError, AttributeError, TypeError):
        raise not_found() from None


def load_team(db: Connection, org_id, team_id) -> dict | None:
    """A team scoped by its org (never by id alone)."""
    return one(
        db,
        "SELECT id, seq, org_id, parent_team_id, name, depth, created_at"
        " FROM teams WHERE id = :id AND org_id = :org",
        id=team_id, org=org_id,
    )


def _lock(db: Connection, org_id, actor_id) -> Access:
    """Lock the org, then the actor's Access as of now (they may have lost rights)."""
    one(db, "SELECT id FROM organizations WHERE id = :o FOR NO KEY UPDATE", o=org_id)
    role = scalar(
        db, "SELECT role FROM memberships WHERE org_id = :o AND user_id = :u", o=org_id, u=actor_id
    )
    if role is None:
        raise not_found()  # removed from the org by a concurrent request
    return access_for(db, org_id, actor_id, role)


def _reload(db: Connection, org_id, team_id) -> dict:
    team = load_team(db, org_id, team_id)
    if team is None:
        raise not_found()  # deleted by a concurrent request
    return team


def lock_team_ref(db: Connection, org_id, actor_id, team_id) -> Access:
    """For event writes that set team_id: org FOR SHARE (serializes against team
    delete and membership changes), then the team must still exist, then the
    actor's Access as of now. team_id None (no team) only takes the lock."""
    one(db, "SELECT id FROM organizations WHERE id = :o FOR SHARE", o=org_id)
    if team_id is not None and load_team(db, org_id, team_id) is None:
        raise not_found()
    role = scalar(
        db, "SELECT role FROM memberships WHERE org_id = :o AND user_id = :u", o=org_id, u=actor_id
    )
    if role is None:
        raise not_found()
    return access_for(db, org_id, actor_id, role)


# ---------------------------------------------------------------- teams

def create_team(db: Connection, org_id, actor_id, name: str, parent_raw: str | None) -> dict:
    access = _lock(db, org_id, actor_id)
    parent = None
    if parent_raw is not None:
        parent = load_team(db, org_id, body_id(parent_raw))
        if parent is None:
            raise not_found()
    if parent is None:
        if not access.is_owner:
            raise forbidden()  # only org owners create root teams
    elif not access.leads_team(parent["id"]):
        raise forbidden()  # lead of the parent or of one of its ancestors
    depth = 1 if parent is None else parent["depth"] + 1
    if depth > MAX_DEPTH:
        raise ApiError(400, "team_too_deep")
    row = one(
        db,
        "INSERT INTO teams (org_id, parent_team_id, name, depth) VALUES (:o, :p, :n, :d)"
        " RETURNING id",
        o=org_id, p=parent["id"] if parent else None, n=name, d=depth,
    )
    return load_team(db, org_id, row["id"])


def update_team(db: Connection, org_id, actor_id, team_id, fields: dict) -> dict:
    access = _lock(db, org_id, actor_id)
    if not access.is_owner:
        raise forbidden()  # demoted by a concurrent request since the 403 check
    team = _reload(db, org_id, team_id)

    if "parent_team_id" in fields:
        parent = None
        if fields["parent_team_id"] is not None:
            parent = load_team(db, org_id, body_id(fields["parent_team_id"]))
            if parent is None:
                raise not_found()
        new_parent_id = parent["id"] if parent else None
        if new_parent_id != team["parent_team_id"]:
            _move(db, team, parent)

    if "name" in fields:
        execute(db, "UPDATE teams SET name = :n WHERE id = :id", n=fields["name"], id=team["id"])
    return load_team(db, org_id, team["id"])


def _move(db: Connection, team: dict, parent: dict | None) -> None:
    """Reparent a team (org row already locked). Cycle before depth."""
    sub = one(
        db,
        "SELECT ARRAY(SELECT team_subtree(ARRAY[CAST(:id AS uuid)])) AS ids",
        id=team["id"],
    )["ids"]
    if parent is not None and parent["id"] in sub:
        raise ApiError(400, "team_cycle")
    deepest = scalar(db, "SELECT max(depth) FROM teams WHERE id = ANY(CAST(:ids AS uuid[]))",
                     ids=[str(i) for i in sub])
    new_depth = 1 if parent is None else parent["depth"] + 1
    if new_depth + (deepest - team["depth"]) > MAX_DEPTH:
        raise ApiError(400, "team_too_deep")
    # One statement, so each row's CHECKs see its new parent and depth together.
    execute(
        db,
        "UPDATE teams SET depth = depth + :delta,"
        " parent_team_id = CASE WHEN id = :id THEN CAST(:p AS uuid) ELSE parent_team_id END"
        " WHERE id = ANY(CAST(:ids AS uuid[]))",
        delta=new_depth - team["depth"], id=team["id"],
        p=str(parent["id"]) if parent else None, ids=[str(i) for i in sub],
    )


def delete_team(db: Connection, org_id, actor_id, team_id) -> None:
    access = _lock(db, org_id, actor_id)
    if not access.is_owner:
        raise forbidden()
    team = _reload(db, org_id, team_id)
    not_empty = scalar(
        db,
        "SELECT EXISTS (SELECT 1 FROM teams WHERE parent_team_id = :id)"
        " OR EXISTS (SELECT 1 FROM events WHERE team_id = :id)",
        id=team["id"],
    )
    if not_empty:
        raise conflict("team_not_empty")
    execute(db, "DELETE FROM teams WHERE id = :id", id=team["id"])  # memberships cascade


# ---------------------------------------------------------------- members

def load_team_member(db: Connection, team_id, user_id) -> dict | None:
    return one(
        db,
        "SELECT u.id, u.email, u.name, u.created_at, tm.role"
        " FROM team_memberships tm JOIN users u ON u.id = tm.user_id"
        " WHERE tm.team_id = :t AND tm.user_id = :u",
        t=team_id, u=user_id,
    )


def add_member(db: Connection, org_id, actor_id, team_id, user_raw: str, role: str) -> dict:
    access = _lock(db, org_id, actor_id)
    team = _reload(db, org_id, team_id)
    if not access.leads_team(team["id"]):
        raise forbidden()  # lost the lead role since the first check
    target = orgs.load_member(db, org_id, body_id(user_raw))
    if target is None:
        raise not_found()  # rule 1: only org members can join a team
    if not access.is_owner:
        # A lead only adds users already in a team of its subtree (so never a first team).
        in_subtree = scalar(
            db,
            "SELECT EXISTS (SELECT 1 FROM team_memberships WHERE org_id = :o AND user_id = :u"
            " AND team_id = ANY(CAST(:led AS uuid[])))",
            o=org_id, u=target["id"], led=list(access.led),
        )
        if not in_subtree:
            raise forbidden()
    if role not in TEAM_ROLES:
        raise validation("role: must be 'lead' or 'member'")
    added = one(
        db,
        "INSERT INTO team_memberships (team_id, org_id, user_id, role) VALUES (:t, :o, :u, :r)"
        " ON CONFLICT (team_id, user_id) DO NOTHING RETURNING role",
        t=team["id"], o=org_id, u=target["id"], r=role,
    )
    if added is None:
        raise conflict("already_member")
    return {**target, "role": added["role"]}


def remove_member(db: Connection, org_id, actor_id, team_id, user_id) -> None:
    access = _lock(db, org_id, actor_id)
    team = _reload(db, org_id, team_id)
    if load_team_member(db, team["id"], user_id) is None:
        raise not_found()  # removed by a concurrent request
    if not access.is_owner:
        if not access.leads_team(team["id"]):
            raise forbidden()
        teams_left = scalar(
            db, "SELECT count(*) FROM team_memberships WHERE org_id = :o AND user_id = :u",
            o=org_id, u=user_id,
        )
        if teams_left <= 1:
            raise forbidden()  # only an owner removes a user from their last team
    execute(db, "DELETE FROM team_memberships WHERE team_id = :t AND user_id = :u",
            t=team["id"], u=user_id)


def list_members_page(db: Connection, team_id, after: int, limit: int) -> list[dict]:
    return all_rows(
        db,
        "SELECT u.id, u.email, u.name, u.created_at, tm.role, tm.seq"
        " FROM team_memberships tm JOIN users u ON u.id = tm.user_id"
        " WHERE tm.team_id = :t AND tm.seq > :after ORDER BY tm.seq LIMIT :lim",
        t=team_id, after=after, lim=limit,
    )

