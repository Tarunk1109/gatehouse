"""Orgs and members. Pipeline: auth > org/member lookup (404) > role (403) > body (400) > service (409)."""
from app import serializers
from app.core import authz
from app.core.db import all_rows, one
from app.core.errors import not_found, validation
from app.core.http import Route, created, no_content, ok
from app.core.validation import normalize_email
from app.orgs import service
from app.orgs.schemas import ROLES, MemberAddBody, MemberPatchBody, OrgCreateBody


def _role(value: str) -> str:
    if value not in ROLES:
        raise validation("role: must be 'owner' or 'staff'")
    return value


def create_org(ctx):
    user = ctx.user()
    body = ctx.json(OrgCreateBody)
    org = service.create_org(ctx.db, user["id"], body.name, body.slug)
    return created({"org": serializers.org(org)})


def list_orgs(ctx):
    user = ctx.user()
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        "SELECT o.id, o.name, o.slug, o.created_at, m.role, m.seq"
        " FROM memberships m JOIN organizations o ON o.id = m.org_id"
        " WHERE m.user_id = :u AND m.seq > :after"
        " ORDER BY m.seq LIMIT :lim",
        u=user["id"], after=page.after, lim=page.fetch,
    )
    return ok(page.result(rows, serializers.org_with_role))


def get_org(ctx):
    org, role = authz.load_org_member(ctx)
    authz.require(role, "org.view")
    return ok({"org": serializers.org(org)})


def list_members(ctx):
    org, role = authz.load_org_member(ctx)
    authz.require(role, "members.view")
    page = ctx.page()
    rows = all_rows(
        ctx.db,
        "SELECT u.id, u.email, u.name, u.created_at, m.role, m.seq"
        " FROM memberships m JOIN users u ON u.id = m.user_id"
        " WHERE m.org_id = :o AND m.seq > :after"
        " ORDER BY m.seq LIMIT :lim",
        o=org["id"], after=page.after, lim=page.fetch,
    )
    return ok(page.result(rows, serializers.member))


def add_member(ctx):
    org, role = authz.load_org_member(ctx)
    authz.require(role, "members.manage")
    body = ctx.json(MemberAddBody)
    target = one(
        ctx.db,
        "SELECT id, email, name, created_at FROM users WHERE email = :e",
        e=normalize_email(body.email),
    )
    if target is None:
        raise not_found()
    member = service.add_member(ctx.db, org["id"], target, _role(body.role))
    return created(serializers.member(member))


def _load_target(ctx, org) -> dict:
    target_id = ctx.path_id("user_id")
    target = service.load_member(ctx.db, org["id"], target_id)
    if target is None:
        raise not_found()
    return target


def patch_member(ctx):
    org, role = authz.load_org_member(ctx)
    target = _load_target(ctx, org)
    authz.require(role, "members.manage")
    body = ctx.json(MemberPatchBody)
    member = service.change_role(ctx.db, org["id"], ctx.user()["id"], target["id"], _role(body.role))
    return ok(serializers.member(member))


def delete_member(ctx):
    org, role = authz.load_org_member(ctx)
    target = _load_target(ctx, org)
    authz.require(role, "members.manage")
    service.remove_member(ctx.db, org["id"], ctx.user()["id"], target["id"])
    return no_content()


ROUTES = [
    Route("POST", "/orgs", create_org),
    Route("GET", "/orgs", list_orgs),
    Route("GET", "/orgs/{org_id}", get_org),
    Route("GET", "/orgs/{org_id}/members", list_members),
    Route("POST", "/orgs/{org_id}/members", add_member),
    Route("PATCH", "/orgs/{org_id}/members/{user_id}", patch_member),
    Route("DELETE", "/orgs/{org_id}/members/{user_id}", delete_member),
]
