"""Owner and lead webhook management."""
import secrets
from typing import Annotated
from pydantic import Field
from app import serializers as ser
from app.core import visibility
from app.core.db import all_rows, one, execute
from app.core.errors import not_found, validation
from app.core.http import Route, ok, created, no_content
from app.core.validation import StrictModel, text
from app.webhooks.outbox import EVENT_TYPES
from app.webhooks.ssrf import resolve

class Body(StrictModel):
    url: text(1, 2048)
    events: Annotated[list[text(1, 64)], Field(min_length=1, max_length=len(EVENT_TYPES))]

def access(ctx):
    ctx.user()
    return visibility.load_access(ctx)[1]

def load(ctx, a):
    row = one(ctx.db, 'SELECT * FROM webhooks WHERE id=:id AND org_id=:org AND (CAST(:owner AS boolean) OR lead_user_id=:uid)', id=ctx.path_id('webhook_id'), org=a.org_id, owner=a.is_owner or not a.is_lead, uid=a.user_id)
    if row is None:
        raise not_found()
    return row

def create(ctx):
    a = access(ctx)
    a.require_lead_scope()
    b = ctx.json(Body)
    if not set(b.events) <= EVENT_TYPES:
        raise validation()
    ctx.release_db()
    resolve(b.url)
    a = visibility.load_access(ctx)[1]
    a.require_lead_scope()
    secret = secrets.token_urlsafe(32)
    row = one(ctx.db, 'INSERT INTO webhooks (org_id,url,event_types,secret,lead_user_id) VALUES (:org,:url,:events,:secret,:lead) RETURNING *', org=a.org_id, url=b.url, events=list(dict.fromkeys(b.events)), secret=secret, lead=None if a.is_owner else a.user_id)
    return created({'webhook': ser.webhook(row), 'secret': secret})

def listing(ctx):
    a = access(ctx)
    a.require_lead_scope()
    p = ctx.page()
    rows = all_rows(ctx.db, 'SELECT * FROM webhooks WHERE org_id=:org AND (CAST(:owner AS boolean) OR lead_user_id=:uid) AND seq>:after ORDER BY seq LIMIT :lim', org=a.org_id, owner=a.is_owner, uid=a.user_id, after=p.after, lim=p.fetch)
    return ok(p.result(rows, ser.webhook))

def delete(ctx):
    a = access(ctx)
    w = load(ctx,a)
    a.require_lead_scope()
    execute(ctx.db, 'DELETE FROM webhooks WHERE id=:id AND org_id=:org', id=w['id'], org=a.org_id)
    return no_content()

def deliveries(ctx):
    a = access(ctx)
    w = load(ctx,a)
    a.require_lead_scope()
    p = ctx.page()
    rows = all_rows(ctx.db, 'SELECT * FROM webhook_attempts WHERE webhook_id=:id AND seq>:after ORDER BY seq LIMIT :lim', id=w['id'], after=p.after, lim=p.fetch)
    return ok(p.result(rows, ser.webhook_attempt))

ROUTES = [Route('POST','/orgs/{org_id}/webhooks',create), Route('GET','/orgs/{org_id}/webhooks',listing), Route('DELETE','/orgs/{org_id}/webhooks/{webhook_id}',delete), Route('GET','/orgs/{org_id}/webhooks/{webhook_id}/deliveries',deliveries)]
