"""Tenancy and error priority for every P1 route: R5, R6.

R5 order: 401 > 404 > 403 > 400 > 409.
R6: another tenant's resource is always 404, never 403, and every nested id is
scoped by its parent (an event id from org A under org B's path is 404).

Note (R5): "owner + unknown email + invalid role" on add-member is 404, per
DECISIONS 21. Public routes ignore Authorization (DECISIONS 31), so they never
give 401. The cancel route and cancelled-event 409s are P3 and not covered here.
"""

from __future__ import annotations

from conftest import (
    DEFAULT_EVENT,
    DEFAULT_TICKET_TYPE,
    assert_error,
    assert_page,
    auth,
    create_event,
    create_ticket_type,
    new_member,
    owner_with_org,
    published_event,
    random_id,
    register_user,
)

BAD_JSON = b'{"this is": not json'
JSON_CT = {"Content-Type": "application/json"}


def _send(client, method, path, token=None, body=None, raw=None, headers=None):
    h = dict(headers or {})
    if token is not None:
        h.update(auth(token))
    if raw is not None:
        h.update(JSON_CT)
        return client.request(method, path, content=raw, headers=h)
    if body is not None:
        return client.request(method, path, json=body, headers=h)
    return client.request(method, path, headers=h)


def _p1_routes(org_id, event_id, tt_id, user_id):
    """Every authenticated P1 route as (method, path, has_body)."""
    o, e, t, u = org_id, event_id, tt_id, user_id
    return [
        ("POST", "/api/orgs", True),
        ("GET", "/api/orgs", False),
        ("GET", f"/api/orgs/{o}", False),
        ("GET", f"/api/orgs/{o}/members", False),
        ("POST", f"/api/orgs/{o}/members", True),
        ("PATCH", f"/api/orgs/{o}/members/{u}", True),
        ("DELETE", f"/api/orgs/{o}/members/{u}", False),
        ("POST", f"/api/orgs/{o}/events", True),
        ("GET", f"/api/orgs/{o}/events", False),
        ("GET", f"/api/orgs/{o}/events/{e}", False),
        ("PATCH", f"/api/orgs/{o}/events/{e}", True),
        ("POST", f"/api/orgs/{o}/events/{e}/publish", False),
        ("POST", f"/api/orgs/{o}/events/{e}/ticket-types", True),
        ("PATCH", f"/api/orgs/{o}/events/{e}/ticket-types/{t}", True),
    ]


def _tenant(client):
    """Org A with owner, staff, a draft event with a ticket type, a draft without
    ticket types, and a published event; plus an outsider who owns org B."""
    owner, o_tok, org = owner_with_org(client)
    staff, s_tok = new_member(client, o_tok, org["id"], "staff")
    draft = create_event(client, o_tok, org["id"], title="Draft")
    tt = create_ticket_type(client, o_tok, org["id"], draft["id"])
    empty = create_event(client, o_tok, org["id"], title="Empty draft")
    pub, pub_tt = published_event(client, o_tok, org["id"], title="Published")
    outsider, x_tok, org_b = owner_with_org(client)
    ev_b = create_event(client, x_tok, org_b["id"], title="B event")
    tt_b = create_ticket_type(client, x_tok, org_b["id"], ev_b["id"])
    return dict(owner=owner, o_tok=o_tok, org=org, staff=staff, s_tok=s_tok, draft=draft, tt=tt,
                empty=empty, pub=pub, pub_tt=pub_tt, outsider=outsider, x_tok=x_tok, org_b=org_b,
                ev_b=ev_b, tt_b=tt_b)


def _snapshot(client, t):
    """Everything an attacker could have changed in org A."""
    oid, tok = t["org"]["id"], t["o_tok"]
    org = client.get(f"/api/orgs/{oid}", headers=auth(tok)).json()
    members = assert_page(client.get(f"/api/orgs/{oid}/members", params={"limit": 100}, headers=auth(tok)))
    events = assert_page(client.get(f"/api/orgs/{oid}/events", params={"limit": 100}, headers=auth(tok)))
    details = [client.get(f"/api/orgs/{oid}/events/{e['id']}", headers=auth(tok)).json()
               for e in events["items"]]
    return org, members, events, details


# --------------------------------------------------------------------------
# R5
# --------------------------------------------------------------------------

def test_error_priority_matrix(client):
    t = _tenant(client)
    oid = t["org"]["id"]
    o_tok, s_tok, x_tok = t["o_tok"], t["s_tok"], t["x_tok"]
    eid, ttid = t["draft"]["id"], t["tt"]["id"]
    before = _snapshot(client, t)

    # 1. No token (or a bad one) is 401, even with a bad body and unknown ids,
    #    and also with real ids.
    for ids in ((random_id(), random_id(), random_id(), random_id()),
                (oid, eid, ttid, t["staff"]["id"]),
                ("not-an-id", "x", "y", "z")):
        for method, path, has_body in _p1_routes(*ids):
            for headers in ({}, {"Authorization": "Bearer not-a-real-token"}, {"Authorization": "Basic abc"}):
                r = _send(client, method, path, raw=BAD_JSON if has_body else None, headers=headers)
                assert_error(r, 401, "unauthenticated")

    # 2. Outsider with a bad body on org A: 404 everywhere.
    for method, path, has_body in _p1_routes(oid, eid, ttid, t["owner"]["id"]):
        if path in ("/api/orgs",):
            continue  # not org-scoped
        r = _send(client, method, path, token=x_tok, raw=BAD_JSON if has_body else None)
        assert_error(r, 404, "not_found")

    # 3. Member with a bad body on an unknown nested id: 404 before 403 and 400.
    re_, rt, ru = random_id(), random_id(), random_id()
    nested_unknown = [
        ("PATCH", f"/api/orgs/{oid}/members/{ru}", True),
        ("DELETE", f"/api/orgs/{oid}/members/{ru}", False),
        ("GET", f"/api/orgs/{oid}/events/{re_}", False),
        ("PATCH", f"/api/orgs/{oid}/events/{re_}", True),
        ("POST", f"/api/orgs/{oid}/events/{re_}/publish", False),
        ("POST", f"/api/orgs/{oid}/events/{re_}/ticket-types", True),
        ("PATCH", f"/api/orgs/{oid}/events/{re_}/ticket-types/{rt}", True),
    ]
    for tok in (o_tok, s_tok):
        for method, path, has_body in nested_unknown:
            r = _send(client, method, path, token=tok, raw=BAD_JSON if has_body else None)
            assert_error(r, 404, "not_found")
    # Ticket type id unknown under a real event.
    r = _send(client, "PATCH", f"/api/orgs/{oid}/events/{eid}/ticket-types/{random_id()}", token=s_tok, raw=BAD_JSON)
    assert_error(r, 404, "not_found")
    # Owner, unknown email AND invalid role: 404 (DECISIONS 21).
    r = _send(client, "POST", f"/api/orgs/{oid}/members", token=o_tok,
              body={"email": f"ghost-{random_id()}@example.com", "role": "emperor"})
    assert_error(r, 404, "not_found")

    # 4. Staff with a bad body on owner-only routes: 403.
    owner_only = [
        ("POST", f"/api/orgs/{oid}/members", True),
        ("PATCH", f"/api/orgs/{oid}/members/{t['owner']['id']}", True),
        ("PATCH", f"/api/orgs/{oid}/members/{t['staff']['id']}", True),
        ("DELETE", f"/api/orgs/{oid}/members/{t['owner']['id']}", False),
    ]
    for method, path, has_body in owner_only:
        r = _send(client, method, path, token=s_tok, raw=BAD_JSON if has_body else None)
        assert_error(r, 403, "forbidden")
        if has_body:
            r = _send(client, method, path, token=s_tok, body={"role": "nope", "email": 5})
            assert_error(r, 403, "forbidden")

    # 5. Allowed caller with a bad body: 400.
    bad_bodies = {
        ("POST", "/api/orgs"): [{"name": "", "slug": "x"}, {"slug": "Not Valid"}],
        ("POST", f"/api/orgs/{oid}/members"): [{"email": t["outsider"]["email"], "role": "boss"}, {"role": "staff"}],
        ("PATCH", f"/api/orgs/{oid}/members/{t['staff']['id']}"): [{"role": "boss"}, {}],
        ("POST", f"/api/orgs/{oid}/events"): [{**DEFAULT_EVENT, "timezone": "Nowhere/Land"}, {"title": "x"}],
        ("PATCH", f"/api/orgs/{oid}/events/{eid}"): [{"title": None}, {"bogus": 1}],
        ("POST", f"/api/orgs/{oid}/events/{eid}/ticket-types"): [{**DEFAULT_TICKET_TYPE, "quantity": 0}, {}],
        ("PATCH", f"/api/orgs/{oid}/events/{eid}/ticket-types/{ttid}"): [{"price_cents": -1}, {"zzz": 1}],
    }
    staff_allowed = {"/api/orgs", f"/api/orgs/{oid}/events", f"/api/orgs/{oid}/events/{eid}",
                     f"/api/orgs/{oid}/events/{eid}/ticket-types",
                     f"/api/orgs/{oid}/events/{eid}/ticket-types/{ttid}"}
    for (method, path), bodies in bad_bodies.items():
        callers = [o_tok] + ([s_tok] if path in staff_allowed else [])
        for tok in callers:
            r = _send(client, method, path, token=tok, raw=BAD_JSON)
            assert_error(r, 400, "validation_error")
            for b in bodies:
                assert_error(_send(client, method, path, token=tok, body=b), 400, "validation_error")

    # 6. Valid body but a state conflict: 409. A bad body on the same request is 400 first.
    taken = t["org"]["slug"]
    assert_error(_send(client, "POST", "/api/orgs", token=s_tok, body={"name": "Dup", "slug": taken}),
                 409, "slug_taken")
    assert_error(_send(client, "POST", "/api/orgs", token=s_tok, body={"name": "", "slug": taken}),
                 400, "validation_error")
    members = f"/api/orgs/{oid}/members"
    assert_error(_send(client, "POST", members, token=o_tok, body={"email": t["staff"]["email"], "role": "owner"}),
                 409, "already_member")
    assert_error(_send(client, "POST", members, token=o_tok, body={"email": t["staff"]["email"], "role": "boss"}),
                 400, "validation_error")
    me = f"/api/orgs/{oid}/members/{t['owner']['id']}"
    assert_error(_send(client, "PATCH", me, token=o_tok, body={"role": "staff"}), 409, "last_owner")
    assert_error(_send(client, "PATCH", me, token=o_tok, body={"role": "boss"}), 400, "validation_error")
    assert_error(_send(client, "DELETE", me, token=o_tok), 409, "last_owner")
    # Staff trying to demote the last owner: 403 beats 409.
    assert_error(_send(client, "PATCH", me, token=s_tok, body={"role": "staff"}), 403, "forbidden")
    assert_error(_send(client, "DELETE", me, token=s_tok), 403, "forbidden")
    # Outsider on the same conflicting request: 404 beats everything.
    assert_error(_send(client, "PATCH", me, token=x_tok, body={"role": "staff"}), 404, "not_found")
    pub_empty = f"/api/orgs/{oid}/events/{t['empty']['id']}/publish"
    for tok in (o_tok, s_tok):
        assert_error(_send(client, "POST", pub_empty, token=tok), 409, "no_ticket_types")
    assert_error(_send(client, "POST", pub_empty, token=x_tok), 404, "not_found")
    assert_error(_send(client, "POST", pub_empty), 401, "unauthenticated")

    # Public routes ignore Authorization: never 401.
    for headers in ({}, {"Authorization": "Bearer junk"}):
        assert_page(client.get("/api/events", params={"org": t["org"]["slug"]}, headers=headers))
        assert client.get(f"/api/events/{t['pub']['id']}", headers=headers).status_code == 200
        assert_error(client.get(f"/api/events/{random_id()}", headers=headers), 404, "not_found")
        assert_error(client.get("/api/events", params={"limit": 0}, headers=headers), 400, "validation_error")

    # None of the failing requests changed anything.
    assert _snapshot(client, t) == before


# --------------------------------------------------------------------------
# R6
# --------------------------------------------------------------------------

def test_cross_tenant_404_matrix(client):
    t = _tenant(client)
    oid, bid = t["org"]["id"], t["org_b"]["id"]
    o_tok, s_tok, x_tok = t["o_tok"], t["s_tok"], t["x_tok"]
    eid, ttid = t["draft"]["id"], t["tt"]["id"]
    pub_id, pub_tt_id = t["pub"]["id"], t["pub_tt"]["id"]
    ev_b, tt_b = t["ev_b"]["id"], t["tt_b"]["id"]
    before = _snapshot(client, t)
    b_before = client.get(f"/api/orgs/{bid}/events/{ev_b}", headers=auth(x_tok)).json()
    candidate, _ = register_user(client)

    valid = {
        "member": {"email": candidate["email"], "role": "staff"},
        "role": {"role": "staff"},
        "event": DEFAULT_EVENT,
        "event_patch": {"title": "Hijacked"},
        "tt": DEFAULT_TICKET_TYPE,
        "tt_patch": {"quantity": 1},
    }

    # 1. Outsider (authenticated, owner of org B) on org A's real resources: 404.
    outsider_cases = [
        ("GET", f"/api/orgs/{oid}", None),
        ("GET", f"/api/orgs/{oid}/members", None),
        ("POST", f"/api/orgs/{oid}/members", valid["member"]),
        ("PATCH", f"/api/orgs/{oid}/members/{t['owner']['id']}", valid["role"]),
        ("PATCH", f"/api/orgs/{oid}/members/{t['staff']['id']}", {"role": "owner"}),
        ("DELETE", f"/api/orgs/{oid}/members/{t['staff']['id']}", None),
        ("POST", f"/api/orgs/{oid}/events", valid["event"]),
        ("GET", f"/api/orgs/{oid}/events", None),
        ("GET", f"/api/orgs/{oid}/events/{eid}", None),
        ("GET", f"/api/orgs/{oid}/events/{pub_id}", None),
        ("PATCH", f"/api/orgs/{oid}/events/{eid}", valid["event_patch"]),
        ("POST", f"/api/orgs/{oid}/events/{eid}/publish", None),
        ("POST", f"/api/orgs/{oid}/events/{eid}/ticket-types", valid["tt"]),
        ("PATCH", f"/api/orgs/{oid}/events/{eid}/ticket-types/{ttid}", valid["tt_patch"]),
        ("PATCH", f"/api/orgs/{oid}/events/{pub_id}/ticket-types/{pub_tt_id}", valid["tt_patch"]),
    ]
    for method, path, body in outsider_cases:
        r = _send(client, method, path, token=x_tok, body=body)
        assert_error(r, 404, "not_found")

    # The outsider's 404 is byte-for-byte the same as for an id that doesn't exist.
    pairs = [
        (f"/api/orgs/{oid}", f"/api/orgs/{random_id()}"),
        (f"/api/orgs/{oid}/events/{eid}", f"/api/orgs/{random_id()}/events/{random_id()}"),
    ]
    for real, fake in pairs:
        a = client.get(real, headers=auth(x_tok))
        b = client.get(fake, headers=auth(x_tok))
        assert (a.status_code, a.json()) == (b.status_code, b.json()), (a.text, b.text)

    # 2. Parent scoping: org A's ids under org B's path, where the caller is B's owner.
    scoped_cases = [
        ("GET", f"/api/orgs/{bid}/events/{eid}", None),
        ("GET", f"/api/orgs/{bid}/events/{pub_id}", None),
        ("PATCH", f"/api/orgs/{bid}/events/{eid}", valid["event_patch"]),
        ("POST", f"/api/orgs/{bid}/events/{eid}/publish", None),
        ("POST", f"/api/orgs/{bid}/events/{eid}/ticket-types", valid["tt"]),
        ("PATCH", f"/api/orgs/{bid}/events/{eid}/ticket-types/{ttid}", valid["tt_patch"]),
        ("PATCH", f"/api/orgs/{bid}/events/{ev_b}/ticket-types/{ttid}", valid["tt_patch"]),   # A's tt under B's event
        ("PATCH", f"/api/orgs/{bid}/members/{t['owner']['id']}", valid["role"]),
        ("DELETE", f"/api/orgs/{bid}/members/{t['staff']['id']}", None),
    ]
    for method, path, body in scoped_cases:
        r = _send(client, method, path, token=x_tok, body=body)
        assert_error(r, 404, "not_found")
    # The reverse: org A's owner using B's ids under A's path.
    reverse_cases = [
        ("GET", f"/api/orgs/{oid}/events/{ev_b}", None),
        ("PATCH", f"/api/orgs/{oid}/events/{ev_b}", valid["event_patch"]),
        ("POST", f"/api/orgs/{oid}/events/{ev_b}/publish", None),
        ("POST", f"/api/orgs/{oid}/events/{ev_b}/ticket-types", valid["tt"]),
        ("PATCH", f"/api/orgs/{oid}/events/{eid}/ticket-types/{tt_b}", valid["tt_patch"]),
        ("PATCH", f"/api/orgs/{oid}/members/{t['outsider']['id']}", valid["role"]),
        ("DELETE", f"/api/orgs/{oid}/members/{t['outsider']['id']}", None),
    ]
    for method, path, body in reverse_cases:
        for tok in (o_tok, s_tok):
            if method in ("PATCH", "DELETE") and "/members/" in path and tok == s_tok:
                continue  # staff on a non-member target is covered in O8
            r = _send(client, method, path, token=tok, body=body)
            assert_error(r, 404, "not_found")

    # Same org, wrong event: a ticket type under a sibling event is 404.
    r = _send(client, "PATCH", f"/api/orgs/{oid}/events/{pub_id}/ticket-types/{ttid}", token=o_tok,
              body=valid["tt_patch"])
    assert_error(r, 404, "not_found")
    r = _send(client, "PATCH", f"/api/orgs/{oid}/events/{eid}/ticket-types/{pub_tt_id}", token=s_tok,
              body=valid["tt_patch"])
    assert_error(r, 404, "not_found")

    # 3. Staff on owner-only member actions: 403 (they can see the org).
    for method, path, body in [
        ("POST", f"/api/orgs/{oid}/members", valid["member"]),
        ("PATCH", f"/api/orgs/{oid}/members/{t['owner']['id']}", valid["role"]),
        ("DELETE", f"/api/orgs/{oid}/members/{t['owner']['id']}", None),
    ]:
        assert_error(_send(client, method, path, token=s_tok, body=body), 403, "forbidden")

    # 4. Public routes: drafts are 404 to everyone, including org B's owner and A's owner.
    for tok in (None, x_tok, o_tok):
        headers = auth(tok) if tok else {}
        assert_error(client.get(f"/api/events/{eid}", headers=headers), 404, "not_found")
        r = client.get(f"/api/events/{pub_id}", headers=headers)
        assert r.status_code == 200, r.text
        listed = assert_page(client.get("/api/events", params={"org": t["org"]["slug"]}, headers=headers))
        assert [e["id"] for e in listed["items"]] == [pub_id]

    # 5. The outsider's own org list and data never show org A.
    mine = assert_page(client.get("/api/orgs", headers=auth(x_tok)))["items"]
    assert [o["id"] for o in mine] == [bid]
    b_events = assert_page(client.get(f"/api/orgs/{bid}/events", headers=auth(x_tok)))["items"]
    assert [e["id"] for e in b_events] == [ev_b]
    b_detail = client.get(f"/api/orgs/{bid}/events/{ev_b}", headers=auth(x_tok)).json()
    assert [tt["id"] for tt in b_detail["ticket_types"]] == [tt_b]

    # Nothing in org A or org B changed.
    assert _snapshot(client, t) == before
    assert candidate["id"] not in {m["user"]["id"] for m in before[1]["items"]}
    b_members = assert_page(client.get(f"/api/orgs/{bid}/members", headers=auth(x_tok)))["items"]
    assert [m["user"]["id"] for m in b_members] == [t["outsider"]["id"]]
    assert b_detail == b_before
