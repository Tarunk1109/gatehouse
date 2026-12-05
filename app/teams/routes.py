"""Teams and team members (Addendum A).

Pipeline: auth (401) > org and team lookups scoped by parent (404) > coarse
right (403) > body (413, 400) > body-referenced ids (404) > fine-grained right
(403) > semantic 400s (team_too_deep, team_cycle, role) > 409. Rights and tree
checks are re-done under the org lock in the service.
"""
from app import serializers
from app.core import authz
from app.core.db import all_rows
from app.core.errors import forbidden, not_found, validation
from app.core.http import Route, created, no_content, ok
from app.core.visibility import access_for
from app.teams import service
from app.teams.schemas import TeamCreateBody, TeamMemberAddBody, TeamPatchBody


def _load_team(ctx, org) -> dict:
    team = service.load_team(ctx.db, org["id"], ctx.path_id("team_id"))
    if team is None:
        raise not_found()
    return team


def create_team(ctx):
    org, role = authz.load_org_member(ctx)
    access = access_for(ctx.db, org["id"], ctx.user()["id"], role)
    if not (access.is_owner or access.is_lead):
        raise forbidden()  # can create neither root nor child teams
    body = ctx.json(TeamCreateBody)
    team = service.create_team(ctx.db, org["id"], ctx.user()["id"], body.name, body.parent_team_id)
    return created({"team": serializers.team(team)})


def list_teams(ctx):
    org, role = authz.load_org_member(ctx)
    authz.require(role, "teams.view")
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        "SELECT id, seq, org_id, parent_team_id, name, created_at FROM teams"
        " WHERE org_id = :o AND seq > :after ORDER BY seq LIMIT :lim",
        o=org["id"], after=page.after, lim=page.fetch,
    )
    return ok(page.result(rows, serializers.team))


def patch_team(ctx):
    org, role = authz.load_org_member(ctx)
    team = _load_team(ctx, org)
    authz.require(role, "teams.admin")
    body = ctx.json(TeamPatchBody)
    fields = {name: getattr(body, name) for name in body.model_fields_set}
    if not fields:
        raise validation("send name, parent_team_id, or both")
    team = service.update_team(ctx.db, org["id"], ctx.user()["id"], team["id"], fields)
    return ok({"team": serializers.team(team)})


def delete_team(ctx):
    org, role = authz.load_org_member(ctx)
    team = _load_team(ctx, org)
    authz.require(role, "teams.admin")
    service.delete_team(ctx.db, org["id"], ctx.user()["id"], team["id"])
    return no_content()


def list_team_members(ctx):
    org, role = authz.load_org_member(ctx)
    team = _load_team(ctx, org)
    authz.require(role, "teams.view")
    page = ctx.page()
    rows = service.list_members_page(ctx.db, team["id"], page.after, page.fetch)
    return ok(page.result(rows, serializers.team_member))


def add_team_member(ctx):
    org, role = authz.load_org_member(ctx)
    team = _load_team(ctx, org)
    access = access_for(ctx.db, org["id"], ctx.user()["id"], role)
    if not access.leads_team(team["id"]):
        raise forbidden()  # owners anywhere, leads in their subtree
    body = ctx.json(TeamMemberAddBody)
    member = service.add_member(ctx.db, org["id"], ctx.user()["id"], team["id"],
                                body.user_id, body.role)
    return created(serializers.team_membership(team["id"], member))


def remove_team_member(ctx):
    org, role = authz.load_org_member(ctx)
    team = _load_team(ctx, org)
    target_id = ctx.path_id("user_id")
    if service.load_team_member(ctx.db, team["id"], target_id) is None:
        raise not_found()
    access = access_for(ctx.db, org["id"], ctx.user()["id"], role)
    if not access.leads_team(team["id"]):
        raise forbidden()
    service.remove_member(ctx.db, org["id"], ctx.user()["id"], team["id"], target_id)
    return no_content()


ROUTES = [
    Route("POST", "/orgs/{org_id}/teams", create_team),
    Route("GET", "/orgs/{org_id}/teams", list_teams),
    Route("PATCH", "/orgs/{org_id}/teams/{team_id}", patch_team),
    Route("DELETE", "/orgs/{org_id}/teams/{team_id}", delete_team),
    Route("GET", "/orgs/{org_id}/teams/{team_id}/members", list_team_members),
    Route("POST", "/orgs/{org_id}/teams/{team_id}/members", add_team_member),
    Route("DELETE", "/orgs/{org_id}/teams/{team_id}/members/{user_id}", remove_team_member),
]
