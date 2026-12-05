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


# --------------------------------------------------------------------------
# R5 / R6 for the P2 order routes
# --------------------------------------------------------------------------

from conftest import (  # noqa: E402
    DECLINED_CARD,
    GOOD_CARD,
    create_order,
    get_order,
    idem_key,
    lines,
    paid_order,
    post_order,
    public_remaining,
    sale_event,
)


def _p2_routes(event_id, order_id, org_id):
    """Every authenticated P2 route as (method, path, has_body). Lists carry ?limit=0."""
    e, o, g = event_id, order_id, org_id
    return [
        ("POST", f"/api/events/{e}/orders", True),
        ("POST", f"/api/orders/{o}/pay", True),
        ("POST", f"/api/orders/{o}/cancel", False),
        ("GET", f"/api/orders/{o}", False),
        ("GET", "/api/me/orders?limit=0", False),
        ("GET", "/api/me/tickets?limit=0", False),
        ("GET", f"/api/orgs/{g}/orders?limit=0", False),
    ]


def _p2_tenant(client):
    owner, o_tok, org = owner_with_org(client)
    staff, s_tok = new_member(client, o_tok, org["id"], "staff")
    ev, (tt,) = sale_event(client, o_tok, org["id"], [{"price_cents": 1000, "quantity": 20, "max_per_order": 5}])
    draft = create_event(client, o_tok, org["id"], title="Draft")
    d_tt = create_ticket_type(client, o_tok, org["id"], draft["id"])
    buyer, b_tok = register_user(client)
    pending = create_order(client, b_tok, ev["id"], lines((tt, 1)))
    paid = paid_order(client, b_tok, ev["id"], lines((tt, 1)))
    outsider, x_tok, org_b = owner_with_org(client)
    xs, xs_tok = new_member(client, x_tok, org_b["id"], "staff")
    ev_b, (tt_b,) = sale_event(client, x_tok, org_b["id"], [{"price_cents": 500, "quantity": 5}])
    b_buyer, bb_tok = register_user(client)
    order_b = paid_order(client, bb_tok, ev_b["id"], lines((tt_b, 1)))
    return dict(owner=owner, o_tok=o_tok, org=org, staff=staff, s_tok=s_tok, ev=ev, tt=tt, draft=draft,
                d_tt=d_tt, buyer=buyer, b_tok=b_tok, pending=pending, paid=paid, outsider=outsider,
                x_tok=x_tok, org_b=org_b, xs_tok=xs_tok, ev_b=ev_b, tt_b=tt_b, bb_tok=bb_tok, order_b=order_b)


def test_error_priority_matrix_orders(client):
    t = _p2_tenant(client)
    oid, eid = t["org"]["id"], t["ev"]["id"]
    o_tok, s_tok, b_tok, x_tok = t["o_tok"], t["s_tok"], t["b_tok"], t["x_tok"]
    pend_id, paid_id = t["pending"]["order"]["id"], t["paid"]["order"]["id"]

    # 1. 401 first: no or bad token, with bad bodies, no key, bad limits, any ids.
    for ids in ((random_id(), random_id(), random_id()), (eid, pend_id, oid), ("x", "y", "z"),
                (t["draft"]["id"], paid_id, t["org_b"]["id"])):
        for method, path, has_body in _p2_routes(*ids):
            for headers in ({}, {"Authorization": "Bearer not-a-real-token"}, {"Authorization": "Basic abc"}):
                r = _send(client, method, path, raw=BAD_JSON if has_body else None, headers=headers)
                assert_error(r, 401, "unauthenticated")

    # 2. Create: an unknown, draft or malformed event is 404 before a missing key or bad body.
    for tok in (b_tok, o_tok, s_tok, x_tok):
        for ev_id in (random_id(), t["draft"]["id"], "not-an-id"):
            r = _send(client, "POST", f"/api/events/{ev_id}/orders", token=tok, raw=BAD_JSON)
            assert_error(r, 404, "not_found")
            r = _send(client, "POST", f"/api/events/{ev_id}/orders", token=tok,
                      body={"items": lines((t["d_tt"], 0))}, headers={"Idempotency-Key": "a" * 300})
            assert_error(r, 404, "not_found")

    # 3. Order routes: a caller who can't see the order gets 404 before 403/400/409.
    for tok in (x_tok, t["xs_tok"], t["bb_tok"]):
        for order_id in (pend_id, paid_id, random_id(), "nope"):
            assert_error(_send(client, "POST", f"/api/orders/{order_id}/pay", token=tok, raw=BAD_JSON),
                         404, "not_found")
            assert_error(_send(client, "POST", f"/api/orders/{order_id}/pay", token=tok,
                               body={"card_number": "1234"}), 404, "not_found")
            assert_error(_send(client, "POST", f"/api/orders/{order_id}/cancel", token=tok), 404, "not_found")
            assert_error(_send(client, "GET", f"/api/orders/{order_id}", token=tok), 404, "not_found")
    for order_id in (random_id(), "nope"):
        assert_error(_send(client, "POST", f"/api/orders/{order_id}/pay", token=b_tok, raw=BAD_JSON),
                     404, "not_found")
    for tok in (x_tok, b_tok):
        assert_error(_send(client, "GET", f"/api/orgs/{oid}/orders?limit=0", token=tok), 404, "not_found")
    assert_error(_send(client, "GET", f"/api/orgs/{random_id()}/orders?cursor=bogus", token=o_tok),
                 404, "not_found")

    # 4. Org members (not the buyer): 403 before 400, 409 and 402.
    for tok in (o_tok, s_tok):
        for order_id in (pend_id, paid_id):
            for body in ({"card_number": "1234"}, {"card_number": DECLINED_CARD}, {"card_number": GOOD_CARD}, {}):
                assert_error(_send(client, "POST", f"/api/orders/{order_id}/pay", token=tok, body=body),
                             403, "forbidden")
            assert_error(_send(client, "POST", f"/api/orders/{order_id}/pay", token=tok, raw=BAD_JSON),
                         403, "forbidden")
            assert_error(_send(client, "POST", f"/api/orders/{order_id}/cancel", token=tok), 403, "forbidden")

    # 5. The buyer on a non-pending order: 400 before 409, and 409 before 402.
    pay_paid = f"/api/orders/{paid_id}/pay"
    assert_error(_send(client, "POST", pay_paid, token=b_tok, body={"card_number": "1234"}), 400, "invalid_card")
    assert_error(_send(client, "POST", pay_paid, token=b_tok, body={"card_number": 42}), 400, "invalid_card")
    assert_error(_send(client, "POST", pay_paid, token=b_tok, raw=BAD_JSON), 400, "validation_error")
    assert_error(_send(client, "POST", pay_paid, token=b_tok, body={}), 400, "validation_error")
    assert_error(_send(client, "POST", pay_paid, token=b_tok, body={"card_number": DECLINED_CARD}),
                 409, "invalid_order_state")
    assert_error(_send(client, "POST", pay_paid, token=b_tok, body={"card_number": GOOD_CARD}),
                 409, "invalid_order_state")
    assert_error(_send(client, "POST", f"/api/orders/{paid_id}/cancel", token=b_tok), 409, "invalid_order_state")

    # 6. Create on a published event: 400s (body, key, foreign ticket type, max) before 409s.
    path = f"/api/events/{eid}/orders"
    assert_error(_send(client, "POST", path, token=b_tok, raw=BAD_JSON, headers={"Idempotency-Key": idem_key()}),
                 400, "validation_error")
    assert_error(_send(client, "POST", path, token=b_tok, body={"items": lines((t["tt"], 1))}),
                 400, "validation_error")
    assert_error(_send(client, "POST", path, token=b_tok, body={"items": lines((t["tt"], 1))},
                       headers={"Idempotency-Key": "a" * 256}), 400, "validation_error")
    key = idem_key()
    assert post_order(client, b_tok, eid, lines((t["tt"], 1)), key=key).status_code == 201
    assert_error(post_order(client, b_tok, eid, lines((t["tt_b"], 1)), key=key), 400, "validation_error")
    assert_error(post_order(client, b_tok, eid, lines((t["tt"], 6)), key=key), 400, "max_per_order_exceeded")
    assert_error(post_order(client, b_tok, eid, lines((t["tt"], 0)), key=key), 400, "validation_error")
    assert_error(post_order(client, b_tok, eid, lines((t["tt"], 2)), key=key), 409, "idempotency_conflict")

    # 7. Lists: an allowed caller with a bad limit or cursor gets 400.
    for tok, p in ((s_tok, f"/api/orgs/{oid}/orders"), (o_tok, f"/api/orgs/{oid}/orders"),
                   (b_tok, "/api/me/orders"), (b_tok, "/api/me/tickets")):
        assert_error(_send(client, "GET", f"{p}?limit=0", token=tok), 400, "validation_error")
        assert_error(_send(client, "GET", f"{p}?cursor=bogus", token=tok), 400, "validation_error")

    # Nothing changed except the one keyed order.
    assert get_order(client, b_tok, pend_id).json() == t["pending"]
    assert get_order(client, b_tok, paid_id).json() == t["paid"]
    assert public_remaining(client, eid) == {t["tt"]["id"]: 17}


def test_cross_tenant_404_matrix_orders(client):
    t = _p2_tenant(client)
    oid, bid = t["org"]["id"], t["org_b"]["id"]
    o_tok, s_tok, x_tok, xs_tok = t["o_tok"], t["s_tok"], t["x_tok"], t["xs_tok"]
    a_orders = [t["pending"]["order"]["id"], t["paid"]["order"]["id"]]
    b_order = t["order_b"]["order"]["id"]

    unknown_order = get_order(client, x_tok, random_id())
    assert_error(unknown_order, 404, "not_found")
    unknown_org = client.get(f"/api/orgs/{random_id()}/orders", headers=auth(x_tok))
    assert_error(unknown_org, 404, "not_found")

    # Org B's members on org A's orders, and vice versa: 404, identical to an unknown id.
    cases = [(tok, o) for tok in (x_tok, xs_tok) for o in a_orders] + \
            [(tok, b_order) for tok in (o_tok, s_tok)]
    for tok, order_id in cases:
        for r in (get_order(client, tok, order_id),
                  _send(client, "POST", f"/api/orders/{order_id}/pay", token=tok, body={"card_number": GOOD_CARD}),
                  _send(client, "POST", f"/api/orders/{order_id}/cancel", token=tok)):
            assert_error(r, 404, "not_found")
            assert r.json() == unknown_order.json()
    for tok, org_id in ((x_tok, oid), (xs_tok, oid), (o_tok, bid), (s_tok, bid)):
        r = client.get(f"/api/orgs/{org_id}/orders", headers=auth(tok))
        assert_error(r, 404, "not_found")
        assert r.json() == unknown_org.json()

    # A ticket type of org A can't be bought through org B's event (and vice versa).
    assert_error(post_order(client, t["b_tok"], t["ev_b"]["id"], lines((t["tt"], 1))), 400, "validation_error")
    assert_error(post_order(client, t["bb_tok"], t["ev"]["id"], lines((t["tt_b"], 1))), 400, "validation_error")

    # Org B's owner buying from org A is a plain attendee there.
    xo = create_order(client, x_tok, t["ev"]["id"], lines((t["tt"], 1)))["order"]
    assert get_order(client, o_tok, xo["id"]).status_code == 200
    assert_error(_send(client, "POST", f"/api/orders/{xo['id']}/cancel", token=o_tok), 403, "forbidden")
    assert_error(get_order(client, xs_tok, xo["id"]), 404, "not_found")

    # Each org's order list shows only its own events' orders.
    a_list = assert_page(client.get(f"/api/orgs/{oid}/orders", headers=auth(o_tok)))["items"]
    assert [o["id"] for o in a_list] == a_orders + [xo["id"]]
    b_list = assert_page(client.get(f"/api/orgs/{bid}/orders", headers=auth(x_tok)))["items"]
    assert [o["id"] for o in b_list] == [b_order]
    assert [o["id"] for o in assert_page(client.get("/api/me/orders", headers=auth(x_tok)))["items"]] == [xo["id"]]
    for tok, expected in ((x_tok, []), (o_tok, []), (t["bb_tok"], t["order_b"]["tickets"]),
                          (t["b_tok"], t["paid"]["tickets"])):
        got = assert_page(client.get("/api/me/tickets", headers=auth(tok)))["items"]
        assert got == expected

    # Nothing changed.
    assert get_order(client, t["b_tok"], a_orders[0]).json() == t["pending"]
    assert get_order(client, t["b_tok"], a_orders[1]).json() == t["paid"]
    assert get_order(client, t["bb_tok"], b_order).json() == t["order_b"]
